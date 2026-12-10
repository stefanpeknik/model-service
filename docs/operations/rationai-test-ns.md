# The rationai-infra-test-ns deployment

model-service beside the EMPAIA test instance, reading slides from the
instance's slide volume. It is the test deployment; the earlier one in
`peknik-ns` (with EMPAIA stand-ins) was removed on 2026-10-30. The namespace
and the EMPAIA services in it are shared: change only the objects listed here.
Release `model-service`, values `deploy/helm/environments/rationai-test/values.yaml`.

## Layout

- control-plane Deployment `model-service-control-plane` with PostgreSQL
  `model-service-postgres`.
- RayService with one CPU worker group (the pipeline runner) and
  one MIG GPU worker group (models) that scales to zero. The runner
  requests the `cpu_worker` Ray resource, which only the CPU group
  advertises, so it never takes the GPU worker's 4 CPUs that
  `prostate-classifier-1` needs (`cpuWorkerResource` in the chart's
  `values.yaml`). GPUs are scarce on the cluster: after testing, check that no
  `gpu-workers` pod remains (it goes about six minutes after the last request).
- Slides: located by the SDK (`get_wsi_path`) and linked. The control plane and both worker groups mount
  the instance's `test-data-storage-pvc` read-only at `/data/Projects`, where
  its CDS plugins mount it, because model-service links the absolute path CDS
  answers. On the workers the claim is read-only on the volume itself, not
  only the mount, so kubelet never re-owns the EMPAIA files to model-service's
  fsGroup (the instance uses 1002, model-service 1000).
- Pixelmaps (`empaia.pixelmapDirectWrite`): the control plane writes EMPAIA
  pixelmaps straight into pixelmapd's HDF5 store instead of uploading them. It
  mounts the same claim read-write on the volume, with the slides mount still
  `readOnly`, and a second mount of subPath `empaia/pixelmaps`
  (pixelmapd's `PMD_DATA_PATH`) at `/mnt/empaia-pixelmaps`. Its pod has no
  fsGroup, since kubelet would re-own the whole read-write claim (subPath
  doesn't limit that), and runs as UID 1000, pixelmapd's, so its files match
  EMPAIA's (`1000:1002` through the directories' setgid bit). Re-adding an
  fsGroup to this pod would chgrp the shared claim.
- Outputs volume `model-service-full-wsi-outputs` at `/mnt/shared` (the allowed
  shared-storage root) and scratch `model-service-full-wsi-scratch` at
  `/mnt/scratch`, which is also the EMPAIA workspace.
- App API: only `http://test-jobs-app-api:10009`.
- Marketplace registration (`empaia.marketplace`): at start, and after each
  catalog reload that changes the apps, the control plane
  registers the prostate app in the instance's marketplace mock and its
  preprocessing trigger in the MDS, with the instance's `mds-secret` client.

The chart creates everything the release needs: PostgreSQL and its claim
(`model-service-postgres`, `model-service-postgres-data`, on `csi-ceph-rbd-du`
since [2026-12-10](postgres-block-storage-2026-12-10.md)), the TensorRT and
Hugging Face cache claims (`model-service-trt-cache`, `model-service-hf-cache`)
and the Secrets `model-service-db` (generated: `postgres-password`,
`database-url`, `provider-context-key`), `model-service-huggingface` and
`model-service-mlflow`. Claims and the database Secret survive `helm
uninstall`. The Hugging Face token and the public MLflow's credentials come
from `deploy/helm/environments/rationai-test/secrets.yaml`, which git ignores
(keys in `environments/secrets.example.yaml`). Only `mds-secret`, the EMPAIA
instance's own client secret, stays the instance's.

Namespace quota is 64 GiB of memory requests; the deployment uses about 31 GiB
idle and 49 GiB with the GPU worker. A RayService image or worker change starts
a second Ray cluster (about 4.5 GiB more) before removing the old one.

## Install

```sh
helm upgrade --install model-service deploy/helm -n rationai-infra-test-ns \
  -f deploy/helm/environments/rationai-test/values.yaml \
  -f deploy/helm/environments/rationai-test/secrets.yaml
```

Every upgrade uses the same arguments. Preview one with `--dry-run=server`;
never apply `helm template` output, which can't read the stored database
Secret and so shows new credentials.

Before 2026-11-25 PostgreSQL, the cache claims and `model-service-db` were
applied by hand. They were adopted into the release once, keeping their data:

```sh
objects="deploy/model-service-postgres svc/model-service-postgres pvc/model-service-postgres-data pvc/model-service-trt-cache pvc/model-service-hf-cache secret/model-service-db"
oc -n rationai-infra-test-ns annotate $objects meta.helm.sh/release-name=model-service meta.helm.sh/release-namespace=rationai-infra-test-ns
oc -n rationai-infra-test-ns label $objects app.kubernetes.io/managed-by=Helm
```

The first upgrade after that needed `--force-conflicts`: `oc apply` still
owned the PostgreSQL Deployment's fields, and Helm 4 applies server-side.

Models and pipelines come from `catalog/`: the values deploy every model
and the pipelines named in `pipelines` (`prostate-heatmap`,
`virchow2-embeddings`, `prov-gigapath-embeddings` and `episeg-heatmap`),
with the `deploy/helm/environments/rationai-test/` patches. The patches load
the prostate and EPISeg weights from copies on the public MLflow, since the
cluster can't reach the internal one. A catalog-only change needs no image rebuild and doesn't restart the control plane: kubelet
updates the mounted catalog ConfigMap (within about a minute) and the control plane
reloads it. If the new catalog doesn't load, the control plane keeps the old one and
`/healthz/catalog` answers 503 with the reason; the control plane log says the same.

## Ship code

Every rollout builds the three images from `uv.lock`, tagged by commit. The
EMPAIA SDK is a git dependency on a GitLab fork, so each build needs
`--ssh default`.
The SDK fetches EMPAIA-Models as a git submodule from gitlab.com, so the
build also needs HTTPS access to gitlab.com.

```sh
REV=$(git rev-parse --short HEAD)
podman build --ssh default -f deploy/images/Dockerfile.ray-cpu \
  -t cerit.io/stefanpeknik/model-service-ray-cpu:unit-$REV .
podman build --ssh default -f deploy/images/Dockerfile.ray-gpu \
  -t cerit.io/stefanpeknik/model-service-ray:unit-$REV .
podman build --ssh default -f deploy/images/Dockerfile.control-plane \
  -t cerit.io/stefanpeknik/model-service-control-plane:unit-$REV .
for image in model-service-ray-cpu model-service-ray model-service-control-plane; do
  podman push cerit.io/stefanpeknik/$image:unit-$REV
done
```

Set the three tags in `environments/rationai-test/values.yaml`, then
`helm upgrade`.

## Upgrading across a document-format change

The release that introduced split, map and gather pipelines changes the
resolved document and every model's digest. Follow [deploying a change of the
pipeline document format](../architecture/deployment.md#deploying-a-change-of-the-pipeline-document-format)
here: stop submissions (the `model-service` entry of `JES_HTTP_TARGETS` is the
shared service's, so changing it needs authorization), wait until
`executions` has no `queued` or `running` row (`oc exec` into
`model-service-postgres` and run the query there), then `helm upgrade`. The
first request to each model rebuilds its TensorRT engine. The CPU worker's
`TMPDIR` is a 32 GiB `emptyDir`, which holds a run's stitched maps: 6 B per
level pixel, so a full-resolution map (EPISeg) fits only on smaller slides.

## Routing jobs here

The instance's JES reaches model-service through its `JES_HTTP_TARGETS`
entry `model-service`, set by hand on the `test-jobs-jes` Deployment to
`http://model-service-control-plane.rationai-infra-test-ns.svc.cluster.local:8080/v1/empaia`.
A `helm upgrade` of the `test-jobs` release reverts it. Changing it touches a
shared service and needs authorization for the task. Releases before the
control-plane rename served it as `model-service-api`; the first upgrade
with the renamed chart needs this entry changed too.

## Try it

```sh
oc -n rationai-infra-test-ns port-forward svc/model-service-control-plane 18080:8080
curl localhost:18080/v1/models
curl localhost:18080/healthz/deployments
curl localhost:18080/healthz/catalog
```

`prostate-classifier-1`, `virchow2` and `prov-gigapath` start the GPU
worker. Start it with a scheduled pipeline run: on a cold cluster a
synchronous `/run` answers 429 until the runner and its models answer, which
the live tests wait out.

## CPU fallback for a GPU model

When the MIG slice is taken, a GPU model can run on the CPU worker with a
temporary patch: `resources.gpus: 0`, the runtime's `tensorrt: false`,
`resources.cpus: 2` and a `resources.memory_gib` that fits beside the runner's
6 GiB in the 10 Gi worker. The runner takes all 4 CPUs of the one CPU
worker, so set `pipelineRunner.deployment.ray_actor_options.num_cpus: 2` for
as long as the patch is on, or the model's replica never gets placed and its
jobs requeue until their deadline. The patch changes the model's digest: jobs
admitted before it fail `model_contract_mismatch`. Revert both together.

## Logs

- Control plane: refused submissions and ignored EMPAIA configuration keys, with
  reasons.
- Pipeline progress and errors: the pipeline runner's JSON lines on the CPU
  worker pod's stdout (`oc logs`), each naming its execution, and the Ray
  dashboard's Serve page; model calls in the model's replica log;
  Python tracebacks also in `/tmp/ray/session_latest/logs/worker-*.err`.
- EMPAIA side: `test-jobs-jes` (job start and end) and `test-jobs-app-api`
  (every App API call of a job).
