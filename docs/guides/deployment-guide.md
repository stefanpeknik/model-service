# Deployment Guide

This guide focuses on one goal: get a model running on Kubernetes through the Helm chart, verify it, and update it safely.

## What This Guide Covers

- Deploying a model after its model file has been added to `catalog/models/`.
- Building the images and preparing an environment folder for your cluster.
- Monitoring rollout health.
- Running a quick endpoint smoke test.
- Updating code/config/model artifact without losing runs.
- Recovering from failed changes.

## What Is Covered Elsewhere

To avoid duplication, deeper topics are documented in dedicated guides:

- Exporting to ONNX, uploading to MLflow, and the model file: [Adding New Models](adding-models.md)
- Running a model over whole slides: [Adding New Pipelines](adding-pipelines.md)
- All YAML knobs and autoscaling fields: [Configuration Reference](configuration-reference.md)
- Incident diagnosis and runtime failure patterns: [Troubleshooting](troubleshooting.md)

## Prerequisites

Before deployment, confirm:

- KubeRay operator is installed and healthy. The chart renders a `ray.io/v1` RayService with Ray 2.58.0.
- You can deploy into your target namespace, and you have `helm` and a registry the cluster can pull from.
- A storage class for the claims the chart creates: `ReadWriteMany` for the model caches and the optional shared volumes, `ReadWriteOnce` for the database.
- A shared volume that callers and the workers both reach, for slides and outputs.
- GPU nodes, if a deployed model asks for a GPU (`resources.gpus`).
- Cluster can access remote dependencies (for example MLflow or Hugging Face, through a proxy if your network needs one).
- Access to the EMPAIA SDK's Git repository (`rationai-empaia` under `[tool.uv.sources]` in `pyproject.toml`). It is not public: ask the maintainers for access. Without it neither `uv sync` nor the image builds work.

## Step 1: Prepare the Model File and the Images

If you still need to export the model or upload it to MLflow, do that first in [Adding New Models](adding-models.md). Once the artifact exists, add the model file in `catalog/models/` and check it with `uv run pytest tests/catalog` as described there.

The code runs from images, not from a downloaded archive. Build the three images from the repository root and push them:

```bash
REV=$(git rev-parse --short HEAD)
podman build --ssh default -f deploy/images/Dockerfile.control-plane \
  -t <registry>/model-service-control-plane:$REV .
podman build --ssh default -f deploy/images/Dockerfile.ray-cpu \
  -t <registry>/model-service-ray-cpu:$REV .
podman build --ssh default -f deploy/images/Dockerfile.ray-gpu \
  -t <registry>/model-service-ray:$REV .
```

- `Dockerfile.control-plane`: the control plane.
- `Dockerfile.ray-cpu`: the Ray head and CPU workers.
- `Dockerfile.ray-gpu`: GPU workers.

`--ssh default` forwards your SSH agent to the step that fetches the EMPAIA SDK. `Dockerfile.cpu` and `Dockerfile.gpu` in the same folder are not used by the chart.

A model file needs no new image. Rebuild only after a change under `src/`.

## Step 2: Create or Update the Environment

An environment is one folder holding what is true for one cluster:

```text
deploy/helm/environments/<environment>/
  values.yaml          # chart values for this cluster
  secrets.yaml         # secret values, never committed
  workers/<name>.yaml  # one file per Ray worker group
  models/<id>.yaml     # optional patches over catalog/models/<id>.yaml
  pipelines/<id>.yaml  # optional patches over catalog/pipelines/<id>.yaml
```

The folders already in `deploy/helm/environments/` are examples for other clusters. They name a private registry, a site proxy, their storage class and their MLflow servers. If you start from a copy, replace every registry, proxy, storage class and MLflow value.

`values.yaml` sets at least:

```yaml
environment: <environment>          # this folder's name
models: ["*"]                       # every catalog/models/*.yaml, or IDs
pipelines: ["*"]                    # every catalog/pipelines/*.yaml, or IDs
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
    mountPath: /mnt/data
```

- Add the model's ID to `models` if you list IDs. A pipeline whose model is not deployed fails the render.
- To let the chart create the shared volume, set `storage.outputSize` and `storage.scratchSize` together, and point `controlPlane.sharedStorage.existingClaim` at `<release>-full-wsi-outputs`.
- A model whose weights come from MLflow needs `MLFLOW_TRACKING_URI` in `modelSettings.env`.

Notes:

- `prostate-classifier-1` and `episeg-1` load their weights from the authors' MLflow server, which is not public. Leave them out of `models`, or point their `loader` at your own copy with a patch in `models/` ([Adding New Models](adding-models.md#environment-patches)).
- `virchow2` and `prov-gigapath` download from gated Hugging Face repositories. The token's account must have accepted their terms.
- Keep advanced tuning in YAML, but use [Configuration Reference](configuration-reference.md) as the source of truth for field meanings.

### Worker Groups

Each file in `workers/` is one entry of the RayService's `workerGroupSpecs`, rendered as a Helm template. A minimal CPU worker group:

```yaml
groupName: cpu-workers
replicas: 0
minReplicas: 0
maxReplicas: 2
rayStartParams:
  num-cpus: "4"
  resources: {{ include "model-service.cpuWorkerRayResources" . }}
template:
  spec:
    securityContext:
      fsGroup: 1000
      runAsUser: 1000
    containers:
      - name: ray-worker
        image: "{{ .Values.rayImage.repository }}:{{ .Values.rayImage.tag }}"
        resources:
          requests: {cpu: 4, memory: 8Gi}
          limits: {cpu: 4, memory: 10Gi, ephemeral-storage: 40Gi}
        env:
          {{- include "model-service.rayEnv" . | nindent 10 }}
          # - name: HTTPS_PROXY
          #   value: <proxy-url>
{{- include "model-service.tmpDirEnv" . | nindent 10 }}
        volumeMounts:
          - name: shared
            mountPath: /mnt/data
{{- include "model-service.tmpDirVolumeMount" . | nindent 10 }}
    volumes:
      - name: shared
        persistentVolumeClaim:
          claimName: <shared-claim>
{{- include "model-service.tmpDirVolume" . | nindent 6 }}
```

- Only CPU worker groups advertise the CPU marker resource in `rayStartParams`. The pipeline runner and every model without a GPU run only there.
- A CPU worker group includes the three `model-service.tmpDir*` helpers ([Local Disk for Stitched Maps](#local-disk-for-stitched-maps)).
- Every group mounts the shared volume at the control plane's `mountPath`.
- A group that runs models also mounts the claims `<release>-trt-cache` at `/mnt/cache` and `<release>-hf-cache` at `/mnt/huggingface_cache`, and takes `HF_TOKEN` from the Secret `<release>-huggingface` and `MLFLOW_TRACKING_USERNAME` / `MLFLOW_TRACKING_PASSWORD` from `<release>-mlflow` where its loaders need them. A CPU-only model needs these on the CPU group too; without the mounts it caches to the container's filesystem.
- A GPU group runs `rayGpuImage`, requests the GPU in `rayStartParams` (`num-gpus`) and in its resources, and does not advertise the CPU marker resource.

If you copy an example environment's worker files instead:

- They `required` `secrets.mlflow.username` and `token`. Fill those in, or delete the `required` line and the two `MLFLOW_TRACKING_*` entries from your copy.
- They include the `peknik.proxyEnv` helper, a site proxy. Delete the line on another network.

The Ray head is not a worker file. Its `HTTPS_PROXY` is set to a site proxy in `templates/rayservice.yaml`: change or delete it there for your network.

Pods run with fixed identities by default: Ray pods as UID 1000 (`templates/rayservice.yaml` and the worker files), the control plane as UID 10001 with group 1000 (`templates/control-plane-deployment.yaml`), PostgreSQL as UID 70 (`templates/postgres.yaml`). The shared volume must let UID or group 1000 write, and the EMPAIA slide volume must let it read. Change them in those files.

### Secrets

Copy `deploy/helm/environments/secrets.example.yaml` to `<environment>/secrets.yaml` and fill it in. Git ignores it.

- `secrets.huggingface.token` is required even when no deployed model is gated. Without a gated model, any non-empty value works.
- `secrets.mlflow.username` and `token`: only where the MLflow server asks for credentials, unless your worker files `required` them.
- Leave the two `secrets.database` values out: the chart generates them on the first install and reads them back on every upgrade.

### Enable EMPAIA (Optional)

Skip this unless the release offers pipelines as [EMPAIA apps](../architecture/empaia.md). EMPAIA is on when `empaia.apiUrls` lists at least one App Service URL:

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
```

The worker files must mount the same workspace claim at `workspaceRoot` and include the chart's `model-service.empaiaEnv`, `model-service.slideVolumeMount`, `model-service.slideVolume` and `model-service.empaiaDns` helpers. Every key is in the [Configuration Reference](configuration-reference.md#7-empaia-settings).

## Step 3: Deploy With Helm

```bash
helm upgrade --install model-service deploy/helm -n <namespace> \
  -f deploy/helm/environments/<environment>/values.yaml \
  -f deploy/helm/environments/<environment>/secrets.yaml
```

Use a dedicated release name while testing. The commands below call it `<release>`.

Preview a change with `--dry-run=server`. Never apply the output of `helm template`: it cannot read the stored database Secret and shows new credentials. It is still a quick check that your values render:

```bash
helm template model-service deploy/helm \
  -f deploy/helm/environments/<environment>/values.yaml \
  -f deploy/helm/environments/<environment>/secrets.yaml > /dev/null
```

`uv run pytest tests/deploy` renders the example environments, not yours, and skips without `helm`.

## Step 4: Watch Rollout

```bash
kubectl get rayservice <release> -n <namespace> -w
kubectl get pods -n <namespace>
kubectl rollout status deployment/<release>-control-plane -n <namespace>
```

If rollout stalls, inspect head logs:

```bash
kubectl logs -n <namespace> -l ray.io/node-type=head --tail=200
```

The control plane becomes ready once PostgreSQL is up. Then ask it what it sees:

```bash
kubectl port-forward -n <namespace> svc/<release>-control-plane 8080:8080

curl localhost:8080/readyz               # 200: the database answers
curl localhost:8080/healthz/catalog      # {"status":"loaded","error":null}
curl localhost:8080/healthz/deployments  # {"status":"ready","missing_routes":[]}
```

`ready` means every model and the pipeline runner has its Serve route, not that a replica is running.

## Step 5: Smoke Test Endpoint

Port-forward Serve service:

```bash
kubectl port-forward -n <namespace> svc/<release>-serve-svc 8000:8000
```

Send one compressed request:

```python
import lz4.frame
import numpy as np
import requests

tile = np.random.randint(0, 255, (3, 512, 512), dtype=np.uint8)
payload = lz4.frame.compress(tile.tobytes())

resp = requests.post(
    "http://localhost:8000/my-model/",
    data=payload,
    headers={"x-input-shape": "3,512,512"},
    timeout=600,
)
resp.raise_for_status()
shape = tuple(map(int, resp.headers["x-output-shape"].split(",")))
print(np.frombuffer(lz4.frame.decompress(resp.content), np.float32).reshape(shape))
```

The tile's type and shape are the model's `input`. A model scaled to zero starts a replica on the first request, so give it a long timeout. `GET /my-model/describe` shows the digest and the execution providers the replica runs.

Then run one pipeline on a slide from the shared volume through the control plane, as in the [Quick Start](../get-started/quick-start.md#step-6-send-a-request).

## Step 6: Update Safely

### Update code

1. Build and push new images (Step 1).
2. Set the three tags in the environment's `values.yaml` and redeploy:

```bash
helm upgrade --install model-service deploy/helm -n <namespace> \
  -f deploy/helm/environments/<environment>/values.yaml \
  -f deploy/helm/environments/<environment>/secrets.yaml
```

3. If old code is still used, you reused a tag: push under a new tag and deploy again.

A new Ray image tag, a worker file or anything else in the Ray cluster's spec makes KubeRay bring up a second Ray cluster and remove the old one once the new one serves, so the namespace needs room for both.

### Update config

1. Edit the model file, its patch, a pipeline file or the environment's values (for example `serving`, `resources`, `batching`).
2. Redeploy with the same Helm command.

The control plane and the Ray cluster do not restart. The control plane picks up the new catalog within a minute or so. A changed model file reloads that model's weights on its running replicas; a changed `resources` replaces them.

### Update model weights (MLflow)

Point the model's `loader.uri` at the new artifact, update `loader.sha256` if it is pinned, and redeploy. With `tensorrt: true` the first replica builds a new engine.

### Releases That Break Executions in Flight

A scheduled execution keeps the pipeline and model digests it was admitted with. A release that changes a model's digest (`loader`, `runtime`, `pre`, `post`, `input`, `output` or `batching.max_size`) makes those executions fail with `model_contract_mismatch`, and a release that replaces Ray workers makes the runs on them start over ([Request Lifecycle](../architecture/request-lifecycle.md)). Before such a release:

1. Stop submissions.
2. Wait until no execution is `queued` or `running`:

```bash
kubectl exec -n <namespace> deployment/<release>-postgres -- \
  psql -U model_service -d model_service -c \
  "SELECT status, count(*) FROM model_service.executions
   WHERE status IN ('queued', 'running') GROUP BY status;"
```

3. Deploy, run one pipeline per changed model, then resume submissions.

Database migrations run when the control plane starts and only go forward.

## Rollback and Recovery

RayService is a CRD, so typical Kubernetes rollout commands are not the main recovery path. Use state inspection and re-apply a known-good spec.

```bash
kubectl get rayservice <release> -n <namespace> -o yaml
kubectl describe rayservice <release> -n <namespace>
kubectl logs -n <namespace> -l ray.io/node-type=head --tail=200
```

`helm rollback <release> <revision> -n <namespace>` re-applies an earlier release, catalog included (`helm history <release> -n <namespace>` lists them). It does not undo database migrations.

## Common Pitfalls

### Pod resources vs replica resources

A model with `resources: {cpus: 4}` cannot schedule onto workers that expose fewer allocatable CPUs. If replicas remain pending, verify worker pod requests/limits and the `resources` of the models and the pipeline runner match. Ray does not enforce `memory_gib`: the pod's memory limit must exceed the sum of the replicas Ray may place on it plus Ray's overhead.

### Image tag cache

With `pullPolicy: IfNotPresent`, a node that already has a tag keeps running it. If you push new code under the same tag, nodes may run the old image. Use a new tag per build.

### The Caches Only Grow

Nothing prunes the two cache claims. `<cacheRoot>/<id>/<first 12 hex digits of the digest>` holds one model's TensorRT engines, and a changed digest starts a new folder. The Hugging Face cache keeps every revision it downloaded. A replica that starts on a full claim fails. Delete the folders whose digest no deployed model has (`GET /v1/models` lists the digests).

### Local Disk for Stitched Maps

A `stitch` gather keeps its map in a file in `TMPDIR` of the pipeline runner's pod, an `emptyDir` limited to `tmpDir.size` (32 GiB by default). A model that gives a score per pixel stitches at the resolution it tiled, tens of gigabytes for a large slide. Set `tmpDir.size` and the pod's `ephemeral-storage` limit to the largest map times the runs one worker stitches at once.

## Multi-Model Deployment

Every file in `catalog/models/` is one model, and `models: ["*"]` deploys them all. Helm renders each into its own Serve application at `/<model-id>` in one `serveConfigV2`, next to the `pipeline-runner` application at `/pipelines`.

Routes are unique because model IDs are file names. Validate each endpoint separately after deploy.

## Related Guides

- [Adding New Models](adding-models.md)
- [Adding New Pipelines](adding-pipelines.md)
- [Configuration Reference](configuration-reference.md)
- [Optimization Guide](optimization-guide.md)
- [Troubleshooting](troubleshooting.md)
- [Architecture Overview](../architecture/overview.md)
