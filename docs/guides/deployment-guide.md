# Deployment Guide

This guide focuses on one goal: get from the repository to a running release on Kubernetes through the Helm chart, verify it, and update it later without losing runs.

## What This Guide Covers

- Building the three images.
- Describing a cluster in an environment folder: values, worker groups, secrets and patches.
- Choosing the models and pipelines a release deploys, and enabling EMPAIA.
- Installing the chart, watching the rollout and running a smoke test.
- Updating code, catalog and configuration without breaking executions in flight.
- Keeping the caches and the workers' local disk within bounds, and uninstalling.

## What Is Covered Elsewhere

To avoid duplication, deeper topics are documented in dedicated guides:

- Every chart value and environment variable: [Configuration Reference](configuration-reference.md)
- Failed rollouts and runtime failure patterns: [Troubleshooting](troubleshooting.md)
- Writing the model and pipeline files a release deploys: [Adding a Model](adding-models.md), [Adding a Pipeline](adding-pipelines.md)

## What Gets Deployed

One Helm release of the chart in `deploy/helm/` (chart name `model-service`) creates:

| Object | Name | What it is |
| --- | --- | --- |
| RayService | `<release>` | The Ray head, the environment's worker groups and the Serve configuration: one application per model at `/<model-id>` and, when any pipeline is deployed, the `pipeline-runner` application at `/pipelines`. |
| Deployment and Service | `<release>-control-plane` | The control plane (FastAPI, port 8080, `ClusterIP`). Two replicas by default. |
| Deployment, Service and claim | `<release>-postgres`, `<release>-postgres-data` | PostgreSQL for the scheduler, one per release. |
| ConfigMap | `<release>-model-catalog` | `catalog.json`: the deployed models and pipelines after the environment's patches. The control plane mounts it. |
| Claims | `<release>-trt-cache`, `<release>-hf-cache` | The model replicas' caches: TensorRT engines, and the Hugging Face Hub cache. |
| Claims (optional) | `<release>-full-wsi-outputs`, `<release>-full-wsi-scratch` | Shared outputs and scratch, created only when `storage.outputSize` is set. |
| Secrets | `<release>-db`, `<release>-huggingface`, `<release>-mlflow` | Database password, database URL and provider-context key; the Hugging Face token; MLflow credentials (only when a username is given). |

KubeRay adds the Service `<release>-serve-svc` (port 8000) in front of Ray Serve. The control plane calls it (`controlPlane.rayServeOrigin` overrides the address), and so do callers of raw inference.

## Prerequisites

Before deployment, you need:

- A Kubernetes cluster with the KubeRay operator. The chart renders a `ray.io/v1` RayService with Ray 2.58.0.
- `helm`, and a registry the cluster can pull from.
- A storage class for the claims the chart creates. The cache claims are `ReadWriteMany`, the database claim is `ReadWriteOnce`.
- A shared volume that callers and the workers both reach: slides are read from it and outputs written to it. Use an existing claim, or let the chart create one with `storage.outputSize`.
- GPU nodes, if any deployed model asks for a GPU (`resources.gpus` in its file).
- A Hugging Face token. The chart requires one even when no deployed model is gated.
- MLflow credentials, if a worker file asks for them. A worker file that passes `MLFLOW_TRACKING_USERNAME` to its workers can require `secrets.mlflow.username`, and the render then fails without it.
- For the image build: read access to the Git repository of the EMPAIA SDK. The package `rationai-empaia` is fetched from Git over SSH, from the URL `pyproject.toml` declares under `[tool.uv.sources]`, so the user who builds needs an SSH key that may read that repository.

---

## Step 1: Build the Images

There are three images, all built from the repository root and installed from `uv.lock`:

| Dockerfile | Runs | Extras installed | Base image |
| --- | --- | --- | --- |
| `deploy/images/Dockerfile.control-plane` | the control plane | `control-plane` | `python:3.12-slim` |
| `deploy/images/Dockerfile.ray-cpu` | the Ray head and CPU workers, so also the pipeline runner | `pipeline-runner`, `models`, `cpu` | `rayproject/ray:2.58.0-py312` (build argument `CPU_BASE_IMAGE`) |
| `deploy/images/Dockerfile.ray-gpu` | GPU workers | `pipeline-runner`, `models`, `gpu` | `rayproject/ray:2.58.0-py312-gpu` (build argument `GPU_BASE_IMAGE`) |

```bash
REV=$(git rev-parse --short HEAD)
podman build --ssh default -f deploy/images/Dockerfile.control-plane \
  -t <registry>/model-service-control-plane:$REV .
podman build --ssh default -f deploy/images/Dockerfile.ray-cpu \
  -t <registry>/model-service-ray-cpu:$REV .
podman build --ssh default -f deploy/images/Dockerfile.ray-gpu \
  -t <registry>/model-service-ray:$REV .
```

Push all three. `--ssh default` forwards your SSH agent to the step that fetches the SDK. Each build ends with a smoke import of its entry points, and the GPU build fails if ONNX Runtime does not list the TensorRT provider. `Dockerfile.cpu` and `Dockerfile.gpu` in the same folder are not used by the chart.

Both Ray images carry the same code. Serve imports every application on the head, so the CPU image has the models' dependencies too.

---

## Step 2: Create an Environment Folder

An environment is one folder, `deploy/helm/environments/<environment>/`. It holds what is true for one cluster and nothing else:

```text
deploy/helm/environments/<environment>/
  values.yaml          # chart values for this cluster
  secrets.yaml         # secret values, never committed
  workers/<name>.yaml  # one file per Ray worker group
  models/<id>.yaml     # optional patches over catalog/models/<id>.yaml
  pipelines/<id>.yaml  # optional patches over catalog/pipelines/<id>.yaml
```

Start from a copy of a folder that is already there. The chart's own `deploy/helm/values.yaml` holds cluster-neutral defaults and a comment for each key.

### Values

`values.yaml` must set at least:

```yaml
environment: <environment>          # this folder's name

workers: [cpu, gpu]                 # file names in workers/

rayImage:
  repository: <registry>/model-service-ray-cpu
  tag: "<tag>"
rayGpuImage:
  repository: <registry>/model-service-ray
  tag: "<tag>"

storage:
  storageClassName: <storage-class>

sharedStorageRoots: [/mnt/data]     # roots callers may name in requests

controlPlane:
  image:
    repository: <registry>/model-service-control-plane
    tag: "<tag>"
  sharedStorage:
    existingClaim: <shared-claim>
    mountPath: /mnt/data             # the chart's default
```

The render fails, naming the key, while `environment`, `rayImage.repository`, `rayImage.tag`, `controlPlane.image.tag`, `storage.storageClassName` or `controlPlane.sharedStorage.existingClaim` is empty. A GPU worker file that names the GPU image requires `rayGpuImage.repository` and `rayGpuImage.tag` the same way.

### Worker Groups

Each file in `workers/` is one entry of the RayService's `workerGroupSpecs`: a group name, replica bounds, `rayStartParams` and a pod template. The files are rendered as Helm templates, so they can use the chart's values and helpers. Copy the worker files of a folder that is already there and change the resources, claims and proxy settings. These must hold:

- A CPU worker group advertises the CPU marker resource in `rayStartParams`:

    ```yaml
    rayStartParams:
      resources: {{ include "model-service.cpuWorkerRayResources" . }}
    ```

    The pipeline runner and every model without a GPU can only be placed on a group that does. GPU groups must not advertise it.
- A CPU worker group includes the three `model-service.tmpDir*` helpers, which put `TMPDIR` on an `emptyDir` ([Local Disk for Stitched Maps](#local-disk-for-stitched-maps)).
- Every group mounts the shared volume at the path the control plane mounts it, and that path is listed in `sharedStorageRoots`.
- Groups that run models mount the two cache claims where `modelSettings.cacheRoot` and `HF_HOME` point (`/mnt/cache` and `/mnt/huggingface_cache` with the defaults), and take the credentials their loaders need from the release's Secrets: `HF_TOKEN` for gated Hugging Face repositories, `MLFLOW_TRACKING_USERNAME` and `MLFLOW_TRACKING_PASSWORD` where MLflow asks for them.
- Pod limits exceed what the Ray replicas placed on the pod reserve, plus Ray's own overhead. A worker with 4 CPUs fits one model that asks for `cpus: 4` and nothing else.

The Ray head's `HTTPS_PROXY` is written in `templates/rayservice.yaml`, not in the values. Change it there for a cluster with another proxy or none.

### Secrets

Copy `deploy/helm/environments/secrets.example.yaml` to `deploy/helm/environments/<environment>/secrets.yaml` and fill it in:

```yaml
secrets:
  database:
    password: ""            # optional, read on the first install only
    providerContextKey: ""  # optional, read on the first install only
  huggingface:
    token: "<token>"        # required
  mlflow:
    username: ""            # only where the MLflow server asks for credentials
    token: ""
```

Leave the two database values out. The chart generates them on the first install and reads them back from the cluster on every upgrade. Git ignores `secrets.yaml`.

### Patches

A file in `models/` or `pipelines/` holds only the keys that differ on this cluster, for example fewer replicas or a smaller batch. The merge rules are in [Adding a Model](adding-models.md#per-environment-differences).

---

## Step 3: Choose Models and Pipelines

Two values pick what the release deploys from `catalog/`:

```yaml
models: ["*"]                    # every catalog/models/*.yaml
pipelines: [prostate-heatmap]    # or named IDs
```

`["*"]` is the default for both. A named ID without a file fails the render, and so does a pipeline that calls a model the release does not deploy. With no pipeline selected, the pipeline runner is not rendered.

---

## Step 4: Enable EMPAIA (Optional)

EMPAIA is off by default. Skip this step unless the release offers pipelines as EMPAIA apps ([EMPAIA Integration](../architecture/empaia.md)).

It is on when `empaia.apiUrls` lists at least one App Service URL. The chart then mounts the workspace and slide volumes and sets the `EMPAIA_*` variables. The minimal block in the environment's `values.yaml`:

```yaml
empaia:
  apiUrls: ["http://<app-service>:<port>"]
  workspaceRoot: /mnt/scratch
  workspaceClaim: <claim shared by the control plane and the workers>
  slideVolume:
    existingClaim: <the installation's slide claim>
    mountPath: <where the slide service mounts it>
  marketplace:
    url: http://<marketplace>:<port>
    organizationId: <organization>
    mdsUrl: http://<medical-data-service>:<port>
```

Every key, including client credentials for the marketplace and the direct pixelmap write, is in the [Configuration Reference](configuration-reference.md#empaia-settings). The worker files must mount the same workspace claim at `workspaceRoot` and include the chart's slide-volume and EMPAIA helpers.

Two things are set on the EMPAIA side: the JES HTTP target that points at this deployment's `/v1/empaia` prefix ([EMPAIA Integration](../architecture/empaia.md#from-providersempaia-to-an-app)), and, without a marketplace mock, the app's listing.

Symptoms and fixes are in [Troubleshooting](troubleshooting.md#empaia-jobs).

---

## Step 5: Deploy With Helm

Installing and upgrading are the same command:

```bash
helm upgrade --install model-service deploy/helm -n <namespace> \
  -f deploy/helm/environments/<environment>/values.yaml \
  -f deploy/helm/environments/<environment>/secrets.yaml
```

Preview a change by adding `--dry-run=server`. Do not apply the output of `helm template`: a render without the cluster cannot read the stored database Secret, so it shows freshly generated credentials, and PostgreSQL still uses the old ones.

`helm template` is still a quick check that the values render:

```bash
helm template model-service deploy/helm \
  -f deploy/helm/environments/<environment>/values.yaml \
  -f deploy/helm/environments/<environment>/secrets.yaml > /dev/null
```

The chart tests render every environment folder too (`uv run pytest tests/deploy`; they are skipped when `helm` is not installed).

---

## Step 6: Watch the Rollout

```bash
kubectl -n <namespace> get rayservice model-service
kubectl -n <namespace> get pods
kubectl -n <namespace> rollout status deployment/model-service-control-plane
```

The control plane applies the database migrations when it starts, so its pods become ready only after PostgreSQL is up. Then ask it what it sees:

```bash
kubectl -n <namespace> port-forward svc/model-service-control-plane 8080:8080

curl localhost:8080/readyz               # 200: the database answers
curl localhost:8080/healthz/catalog      # {"status":"loaded","error":null}
curl localhost:8080/healthz/deployments  # {"status":"ready","missing_routes":[]}
curl localhost:8080/v1/models
curl localhost:8080/v1/pipelines
```

`/healthz/deployments` compares Ray Serve's routes with the catalog. `ready` means the applications are deployed, not that a replica is warm. With `min_replicas: 0` a model has no replica until the first request, and that request waits for a worker pod, the weights and, with TensorRT, an engine build.

---

## Step 7: Smoke Test

Run one pipeline on a slide from the shared volume. The [Quick Start](../get-started/quick-start.md) has the `curl` calls for a synchronous run and for a scheduled one. On a cold cluster prefer the scheduled run: a synchronous `/run` answers 429 until the runner and the models have replicas, while a scheduled execution waits for them.

---

## Step 8: Update Safely

### What a Change Needs

- A model or pipeline file in `catalog/`, a patch, or the `models` and `pipelines` values: `helm upgrade`. No image build.
- Anything under `src/`: a component, a data format, the service itself: Build and push new images, set the three tags, `helm upgrade`.
- Control-plane values: `helm upgrade`. The control plane rolls one pod at a time and never drops below its replica count.
- A worker file, a Ray image tag, or anything else in the Ray cluster's spec: `helm upgrade`. By default KubeRay then brings up a second Ray cluster and removes the old one once the new one serves, so the namespace needs room for both for a while.

A catalog-only upgrade does not restart the control plane. Kubernetes updates the mounted ConfigMap with a delay, typically up to a minute or so. The control plane looks at the files every `CATALOG_RELOAD_SECONDS` (10 by default) and swaps the new catalog in. If the new catalog does not load, the old one keeps serving and `GET /healthz/catalog` answers 503 with the error. Ray Serve gets the same change through the RayService's Serve configuration, without a new cluster. A change of only the model document reaches the running replicas as a new `user_config`: each builds its model again, weights included, without a new replica.

### Releases That Break Executions in Flight

A deploy that replaces Ray workers interrupts the runs on them. A synchronous caller gets an error and has to call again. A scheduled execution loses its attempt, and another attempt starts from the first tile.

A scheduled execution stores the resolved pipeline document and the digests of its models when it is admitted, and every attempt sends that stored document. Two kinds of release therefore break executions admitted before them:

- A release that changes a model's digest: its `loader`, `runtime`, `pre`, `post`, `input`, `output` or `batching.max_size`. The runner finds the model running another declaration and the attempt fails with `model_contract_mismatch`. The failure is retryable, so the execution fails for good once it has used `PROCESSING_ATTEMPTS`.
- A release whose code reads the resolved document differently. The runner refuses the stored document as an invalid request and the execution fails on that attempt.

Before such a release, have no executions in flight:

1. Stop submissions. Ask shared-storage callers to pause. For EMPAIA, stop routing jobs to this deployment or pick a window without any.
2. Wait for the queue to drain. In the scheduler's database (database, user and schema are all named `model_service`) no execution may be `queued` or `running`:

    ```bash
    kubectl -n <namespace> exec deployment/model-service-postgres -- \
      psql -U model_service -d model_service -c \
      "SELECT status, count(*) FROM model_service.executions
       WHERE status IN ('queued', 'running') GROUP BY status;"
    ```

    Cancel what is left with `POST /v1/executions/{id}/cancel` and have its submitter resubmit after the deploy.
3. Deploy the images and the chart with the usual command.
4. Expect each changed ONNX model with `tensorrt: true` to build its engine again on the first request, because the cache folder is named after the digest.
5. Resume submissions and run one pipeline per model before telling callers.

A change that leaves every model's digest alone needs none of this. Adding a pipeline, changing a pipeline's steps or defaults, or changing a model's `serving`, `resources` or `batching.wait_s` does not touch executions already admitted.

The control plane migrates the database schema at start, and migrations only go forward. Before a release with an incompatible schema change, drain the queue the same way instead of running old and new control planes against one database.

---

## Common Pitfalls

### The Caches Only Grow

Model replicas write to the two cache claims and nothing prunes them.

- `<cacheRoot>/<id>/<first 12 hex digits of the digest>` holds what one model's runtime compiles: ONNX Runtime's TensorRT engines. A changed digest starts a new folder and the old one stays.
- The Hugging Face cache (`HF_HOME`) keeps every revision it downloaded.

MLflow artifacts are not cached. A replica downloads its artifact into a temporary folder at each start and removes it once the runtime has loaded it.

A full claim shows when a replica starts: it cannot write its engine or its Hugging Face files and fails. To free space, delete the folders whose digest no deployed model has. `GET /v1/models` gives each deployed model's digest. Wait until a rollout has finished, because replicas of the previous version read their folders until they stop.

### Local Disk for Stitched Maps

A `stitch` gather keeps its map in a memory-mapped file in the temp folder (`TMPDIR`) of the pipeline runner's pod, and the next stage deletes it after reading it. Peak disk use of one run is its largest stitched map, and the runs on one worker share the folder.

Every CPU worker file includes the chart's `tmpDir` helpers, which put `TMPDIR` on an `emptyDir` whose `sizeLimit` is `tmpDir.size` (32 GiB by default). A pipeline whose model gives one score per tile stitches a small map of one pixel per tile. One whose model gives a score per pixel stitches at the resolution it tiled, which for a large slide is tens of gigabytes. Set `tmpDir.size` and the pod's `ephemeral-storage` limit to the largest map times the runs one worker stitches at once. Kubernetes evicts a pod whose `emptyDir` passes its limit.

## Uninstall

```bash
helm uninstall model-service -n <namespace>
```

The claims (database, caches, outputs and scratch) and the Secret `<release>-db` carry `helm.sh/resource-policy: keep` and stay. A later install under the same release name finds the Secret and keeps its password and provider-context key, so the kept database stays readable. Delete those objects by hand only when the executions and caches are no longer needed.

## Related Guides

- [Configuration Reference](configuration-reference.md)
- [Troubleshooting](troubleshooting.md)
- [EMPAIA Integration](../architecture/empaia.md)
- [Architecture Overview](../architecture/overview.md)
