# Deployment Guide

This guide focuses on one goal: get from the repository to a running release on Kubernetes through the Helm chart, verify it, and update it without losing runs.

## What This Guide Covers

- Building the images and preparing an environment folder.
- Choosing the models and pipelines a release serves, and enabling EMPAIA.
- Deploying with Helm, monitoring the rollout and running a smoke test.
- Updating a release without losing runs, and uninstalling it.

## What Is Covered Elsewhere

- Every chart value and environment variable: [Configuration Reference](configuration-reference.md)
- Failed rollouts and runtime failure patterns: [Troubleshooting](troubleshooting.md)
- Writing the model and pipeline files a release deploys: [Adding a Model](adding-models.md), [Adding a Pipeline](adding-pipelines.md)

## What Gets Deployed

One Helm release of the chart in `deploy/helm/` (chart name `model-service`) creates:

| Object | Name | What it is |
| --- | --- | --- |
| RayService | `<release>` | The Ray head, the worker groups and one Serve application per model at `/<model-id>`, plus `pipeline-runner` at `/pipelines`. |
| Deployment and Service | `<release>-control-plane` | The control plane (port 8080, `ClusterIP`). Two replicas by default. |
| Deployment, Service and claim | `<release>-postgres`, `<release>-postgres-data` | PostgreSQL for the scheduler. |
| ConfigMap | `<release>-model-catalog` | `catalog.json`: the deployed models and pipelines after the environment's patches. |
| Claims | `<release>-trt-cache`, `<release>-hf-cache` | The model replicas' caches: TensorRT engines and the Hugging Face cache. |
| Claims (optional) | `<release>-full-wsi-outputs`, `<release>-full-wsi-scratch` | Shared outputs and scratch, created only when `storage.outputSize` is set. |
| Secrets | `<release>-db`, `<release>-huggingface`, `<release>-mlflow` | Database credentials and provider-context key; the Hugging Face token; MLflow credentials (only when a username is given). |

KubeRay adds the Service `<release>-serve-svc` (port 8000) in front of Ray Serve.

## Prerequisites

- A Kubernetes cluster with the KubeRay operator. The chart renders a `ray.io/v1` RayService with Ray 2.58.0.
- `helm`, and a registry the cluster can pull from.
- A storage class for the chart's claims: `ReadWriteMany` for the caches, `ReadWriteOnce` for the database.
- A shared volume that callers and the workers both reach, for slides and outputs. Use an existing claim, or let the chart create one with `storage.outputSize`.
- GPU nodes, if a deployed model asks for a GPU (`resources.gpus`).
- A Hugging Face token. The chart requires one even when no deployed model is gated.
- MLflow credentials, if a worker file asks for them.
- For the image build: an SSH key that may read the Git repository of the EMPAIA SDK (`rationai-empaia` under `[tool.uv.sources]` in `pyproject.toml`).

---

## Step 1: Build the Images

Three images are built from the repository root:

| Dockerfile | Runs | Extras installed | Base image |
| --- | --- | --- | --- |
| `deploy/images/Dockerfile.control-plane` | the control plane | `control-plane` | `python:3.12-slim` |
| `deploy/images/Dockerfile.ray-cpu` | the Ray head and CPU workers | `pipeline-runner`, `models`, `cpu` | `rayproject/ray:2.58.0-py312` (`CPU_BASE_IMAGE`) |
| `deploy/images/Dockerfile.ray-gpu` | GPU workers | `pipeline-runner`, `models`, `gpu` | `rayproject/ray:2.58.0-py312-gpu` (`GPU_BASE_IMAGE`) |

```bash
REV=$(git rev-parse --short HEAD)
podman build --ssh default -f deploy/images/Dockerfile.control-plane \
  -t <registry>/model-service-control-plane:$REV .
podman build --ssh default -f deploy/images/Dockerfile.ray-cpu \
  -t <registry>/model-service-ray-cpu:$REV .
podman build --ssh default -f deploy/images/Dockerfile.ray-gpu \
  -t <registry>/model-service-ray:$REV .
```

Push all three. `--ssh default` forwards your SSH agent to the step that fetches the SDK. `Dockerfile.cpu` and `Dockerfile.gpu` in the same folder are not used by the chart.

---

## Step 2: Create an Environment Folder

An environment is one folder holding what is true for one cluster:

```text
deploy/helm/environments/<environment>/
  values.yaml          # chart values for this cluster
  secrets.yaml         # secret values, never committed
  workers/<name>.yaml  # one file per Ray worker group
  models/<id>.yaml     # optional patches over catalog/models/<id>.yaml
  pipelines/<id>.yaml  # optional patches over catalog/pipelines/<id>.yaml
```

Start from a copy of an existing folder. The chart's own `deploy/helm/values.yaml` holds the defaults and a comment for each key.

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

The render fails, naming the key, while a required one is empty.

### Worker Groups

Each file in `workers/` is one entry of the RayService's `workerGroupSpecs`, rendered as a Helm template. Copy an existing folder's files and change the resources, claims and proxy settings. These must hold:

- A CPU worker group advertises the CPU marker resource in `rayStartParams`:

    ```yaml
    rayStartParams:
      resources: {{ include "model-service.cpuWorkerRayResources" . }}
    ```

    The pipeline runner and every model without a GPU run only on such a group. GPU groups must not advertise it.
- A CPU worker group includes the three `model-service.tmpDir*` helpers ([Local Disk for Stitched Maps](#local-disk-for-stitched-maps)).
- Every group mounts the shared volume at the control plane's mount path, which is listed in `sharedStorageRoots`.
- Groups that run models mount the two cache claims where `modelSettings.cacheRoot` and `HF_HOME` point (`/mnt/cache` and `/mnt/huggingface_cache` by default), and take `HF_TOKEN`, `MLFLOW_TRACKING_USERNAME` and `MLFLOW_TRACKING_PASSWORD` from the release's Secrets where their loaders need them.
- Pod limits exceed what the Ray replicas placed on the pod reserve, plus Ray's own overhead.

The Ray head's `HTTPS_PROXY` is written in `templates/rayservice.yaml`, not in the values.

### Secrets

Copy `deploy/helm/environments/secrets.example.yaml` to `<environment>/secrets.yaml` and fill it in:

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

Leave the two database values out: the chart generates them on the first install and reads them back on every upgrade. Git ignores `secrets.yaml`.

### Patches

A file in `models/` or `pipelines/` holds only the keys that differ on this cluster. The merge rules are in [Adding a Model](adding-models.md#per-environment-differences).

---

## Step 3: Choose Models and Pipelines

The chart values `models` and `pipelines` name what this deployment runs:

```yaml
models: ["*"]                    # every catalog/models/*.yaml
pipelines: [prostate-heatmap]    # or named IDs
```

`["*"]` is the default for both. A named ID without a file, or a pipeline whose model is not deployed, fails the render.

Check where each model's weights come from before you pick it:

- `virchow2` and `prov-gigapath` download from Hugging Face. Both are gated: the token's account must have accepted their terms.
- `prostate-classifier-1` and `episeg-1` download from an MLflow server by `mlflow-artifacts:` URI. Set `MLFLOW_TRACKING_URI` in `modelSettings.env` to a server that holds those artifacts. If yours holds copies under other run IDs, patch the model's `loader` in the environment's `models/` folder.

---

## Step 4: Enable EMPAIA (Optional)

Skip this step unless the release offers pipelines as [EMPAIA apps](../architecture/empaia.md). EMPAIA is on when `empaia.apiUrls` lists at least one App Service URL:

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

Every key is in the [Configuration Reference](configuration-reference.md#empaia-settings). The worker files must mount the same workspace claim at `workspaceRoot` and include the chart's slide-volume and EMPAIA helpers.

On the EMPAIA side, set the JES HTTP target that points at this deployment's `/v1/empaia` prefix ([EMPAIA Integration](../architecture/empaia.md#from-providersempaia-to-an-app)) and, without a marketplace mock, the app's listing. Symptoms and fixes are in [Troubleshooting](troubleshooting.md#empaia-jobs).

---

## Step 5: Deploy With Helm

Installing and upgrading are the same command:

```bash
helm upgrade --install model-service deploy/helm -n <namespace> \
  -f deploy/helm/environments/<environment>/values.yaml \
  -f deploy/helm/environments/<environment>/secrets.yaml
```

Preview a change with `--dry-run=server`. Never apply the output of `helm template`, which generates new database credentials. It is still a quick check that the values render:

```bash
helm template model-service deploy/helm \
  -f deploy/helm/environments/<environment>/values.yaml \
  -f deploy/helm/environments/<environment>/secrets.yaml > /dev/null
```

`uv run pytest tests/deploy` renders every environment folder too.

---

## Step 6: Watch the Rollout

```bash
kubectl -n <namespace> get rayservice model-service
kubectl -n <namespace> get pods
kubectl -n <namespace> rollout status deployment/model-service-control-plane
```

The control plane becomes ready once PostgreSQL is up. Then ask it what it sees:

```bash
kubectl -n <namespace> port-forward svc/model-service-control-plane 8080:8080

curl localhost:8080/readyz               # 200: the database answers
curl localhost:8080/healthz/catalog      # {"status":"loaded","error":null}
curl localhost:8080/healthz/deployments  # {"status":"ready","missing_routes":[]}
curl localhost:8080/v1/models
curl localhost:8080/v1/pipelines
```

`ready` means the applications are deployed, not that a replica is warm.

---

## Step 7: Smoke Test

Run one pipeline on a slide from the shared volume, with the calls from the [Quick Start](../get-started/quick-start.md). On a cold cluster prefer the scheduled run: `/run` answers 429 until the runner and the models have replicas.

---

## Step 8: Update Safely

### What a Change Needs

- A model or pipeline file in `catalog/`, a patch, or the `models` and `pipelines` values: `helm upgrade`. No image build.
- Anything under `src/`: build and push new images, set the three tags, `helm upgrade`.
- Control-plane values: `helm upgrade`.
- A worker file, a Ray image tag, or anything else in the Ray cluster's spec: `helm upgrade`. KubeRay brings up a second Ray cluster and removes the old one once the new one serves, so the namespace needs room for both.

A catalog-only upgrade restarts nothing: the control plane picks the new catalog up within a minute or so, or keeps the old one and answers 503 on `GET /healthz/catalog` ([Troubleshooting](troubleshooting.md#a-catalog-file-does-not-load)).

### Releases That Break Executions in Flight

A deploy that replaces Ray workers makes the runs on them start over ([Request Lifecycle](../architecture/request-lifecycle.md#what-a-deploy-or-a-lost-replica-does-to-a-run)). A scheduled execution also keeps the pipeline document and model digests it was admitted with, so two kinds of release break executions admitted before them:

- A release that changes a model's digest: its `loader`, `runtime`, `pre`, `post`, `input`, `output` or `batching.max_size`. Attempts fail with `model_contract_mismatch` until `PROCESSING_ATTEMPTS` are used up.
- A release whose code reads the resolved document differently. The execution fails on that attempt.

Before such a release, have no executions in flight:

1. Stop submissions. For EMPAIA, stop routing jobs to this deployment or pick a window without any.
2. Wait for the queue to drain: no execution may be `queued` or `running`.

    ```bash
    kubectl -n <namespace> exec deployment/model-service-postgres -- \
      psql -U model_service -d model_service -c \
      "SELECT status, count(*) FROM model_service.executions
       WHERE status IN ('queued', 'running') GROUP BY status;"
    ```

    Cancel what is left with `POST /v1/executions/{id}/cancel` and resubmit it after the deploy.
3. Deploy.
4. Expect each changed ONNX model with `tensorrt: true` to build its engine again on the first request.
5. Run one pipeline per model, then resume submissions.

Adding a pipeline, changing a pipeline's steps or defaults, or changing a model's `serving`, `resources` or `batching.wait_s` leaves the digests alone and needs none of this.

Database migrations run when the control plane starts and only go forward. Drain the queue the same way before a release with an incompatible schema change.

---

## Common Pitfalls

### The Caches Only Grow

Nothing prunes the two cache claims.

- `<cacheRoot>/<id>/<first 12 hex digits of the digest>` holds one model's TensorRT engines. A changed digest starts a new folder and the old one stays.
- The Hugging Face cache (`HF_HOME`) keeps every revision it downloaded.

A replica that starts on a full claim fails. To free space, delete the folders whose digest no deployed model has (`GET /v1/models` gives the digests), after the rollout has finished.

### Local Disk for Stitched Maps

A `stitch` gather keeps its map in a file in `TMPDIR` of the pipeline runner's pod, an `emptyDir` limited to `tmpDir.size` (32 GiB by default). A model that gives a score per pixel stitches at the resolution it tiled, tens of gigabytes for a large slide. Set `tmpDir.size` and the pod's `ephemeral-storage` limit to the largest map times the runs one worker stitches at once. Kubernetes evicts a pod whose `emptyDir` passes its limit.

## Uninstall

```bash
helm uninstall model-service -n <namespace>
```

The claims and the Secret `<release>-db` stay (`helm.sh/resource-policy: keep`), so a later install under the same release name can read the kept database. Delete them by hand when they are no longer needed.

## Related Guides

- [Configuration Reference](configuration-reference.md)
- [Troubleshooting](troubleshooting.md)
- [EMPAIA Integration](../architecture/empaia.md)
- [Architecture Overview](../architecture/overview.md)
