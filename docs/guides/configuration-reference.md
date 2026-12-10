# Configuration Reference

This guide documents the current Helm-based configuration model for Model Service.

## 1. Configuration Layout

Model Service uses catalog files in `catalog/` and the Helm chart in `deploy/helm/`:

- `catalog/models/`: One file per model (loader, runtime, pre/post-processing, batching, resources, serving). Each becomes one Ray Serve application.
- `catalog/pipelines/`: One file per pipeline. All of them run in one Serve application, the pipeline runner.
- `deploy/helm/values.yaml`: Chart defaults, with a comment for each key.
- `deploy/helm/environments/<environment>/values.yaml`: The values of one cluster, passed with `-f`.
- `deploy/helm/environments/<environment>/secrets.yaml`: That cluster's secret values, never committed (keys in `environments/secrets.example.yaml`).
- `deploy/helm/environments/<environment>/workers/`: Worker group definitions (CPU/GPU pools).
- `deploy/helm/environments/<environment>/models/`, `pipelines/`: Optional patches over the catalog files of the same name.
- `deploy/helm/templates/rayservice.yaml`: Template that renders RayService with combined `serveConfigV2`.

The keys of model, pipeline and component files are in the generated [models](../reference/models.md), [pipelines](../reference/pipelines.md) and [components](../reference/components.md) references.

These values pick what a release deploys:

- `environment` (required): The folder under `deploy/helm/environments/` this release uses.
- `models` (`["*"]`): Every file in `catalog/models/`, or a list of IDs.
- `pipelines` (`["*"]`): The same for `catalog/pipelines/`. Each pipeline's models must be deployed too. With none, the pipeline runner is not rendered.
- `workers` (`[]`): File names (without `.yaml`) in the environment's `workers/` folder.

A patch holds only the keys that differ on that cluster ([Adding New Models](adding-models.md#environment-patches)).

## 2. Application Definition

Each file in `catalog/models/` defines one Serve application:

```yaml
loader: {use: mlflow, uri: "mlflow-artifacts:/<experiment>/<run>/artifacts/model.onnx"}
runtime: {use: onnx, tensorrt: true, workspace_gib: 8, optimization_level: 3, threads: 4}
post: [{use: class_scores}]
input: {type: image, shape: [3, 512, 512], mpp: 0.468}
output: {type: scores, shape: [1, 1, 1], range: [0, 1]}
batching: {max_size: 256, wait_s: 0.05}
resources: {gpus: 1, cpus: 4, memory_gib: 12}
serving: {max_replicas: 4}
```

Field summary:

- `loader`: Where the weights come from (`mlflow`, `huggingface`, `local`).
- `runtime`: What runs them (`onnx`, `timm`) and its options.
- `pre`, `post`: Transforms before and after the runtime.
- `input`, `output`: What the model takes and returns. Every call is checked against them.
- `batching`, `resources`, `serving`: See [3. Deployment-Level Tuning](#3-deployment-level-tuning).

Settings every model gets:

- `modelSettings.cacheRoot` (`/mnt/cache/trt_cache`, required): Where a runtime keeps what it compiles, below `<cacheRoot>/<id>/<first 12 hex digits of the digest>`. Must be on a volume the model workers mount.
- `modelSettings.setupTimeoutSeconds` (`1800`): Limit on setting up each model application's `runtime_env`. Empty leaves Ray's default of 600.
- `modelSettings.env` (`{HF_HOME: /mnt/huggingface_cache}`): Environment variables of every model replica. An environment adds its own, typically `MLFLOW_TRACKING_URI`.

## 3. Deployment-Level Tuning

Main knobs in a model file, and the Serve option each becomes:

- `serving.max_ongoing_requests` → `max_ongoing_requests`: Max concurrent requests per replica. Default 2 × `batching.max_size`.
- `serving.max_queued_requests` → `max_queued_requests`: Backpressure queue limit. Default 16 × `batching.max_size`.
- `serving.min_replicas`, `serving.max_replicas`, `serving.target_ongoing_requests`, `serving.downscale_delay_s` → `autoscaling_config`: Min/max replicas (default 0 and 4), scale target (default half of `batching.max_size`, at least 1) and Ray's scale-down delay.
- `resources.cpus`, `resources.gpus`, `resources.memory_gib` → `ray_actor_options`: CPU (default 1), GPU (default 0, fractions share one) and memory (required, in GiB) reservation per replica. A model without a GPU also requests the CPU marker resource ([4. Cluster and Worker Resources](#4-cluster-and-worker-resources)).
- `batching.max_size`, `batching.wait_s`: The largest batch the runtime gets, and how long the model host waits for more tiles before it runs a smaller one.
- `serving.max_concurrent_runs`: Scheduled pipeline runs that may use the model at once. Default `controlPlane.perModelLimit`.

Example serving block:

```yaml
serving:
  min_replicas: 0
  max_replicas: 4
  target_ongoing_requests: 32
```

### Autoscaling Strategies

In addition to `min_replicas`, `max_replicas`, and `target_ongoing_requests`, a model file sets the scale-down delay:

```yaml
serving:
  min_replicas: 1
  max_replicas: 10
  target_ongoing_requests: 20
  downscale_delay_s: 600
```

Practical guidance:

- Lower `target_ongoing_requests` for latency-sensitive or compute-heavy models.
- Keep `downscale_delay_s` higher to avoid frequent scale up/down oscillation, and long enough for requeued runs ([Cold Starts of Scheduled Runs](../architecture/queues-and-backpressure.md#cold-starts-of-scheduled-runs)).
- Set `min_replicas: 1` to avoid the cold start of a model scaled to zero.

### Pipeline Runner

`pipelineRunner.deployment` is passed to Ray Serve as the options of the `PipelineRunner` deployment. Any Serve deployment option can be added there, `upscale_delay_s` included, and Helm keeps the defaults an environment does not name.

- `max_ongoing_requests` (`4`): Runs one replica executes at once.
- `max_queued_requests` (`4`): Runs waiting for a replica before Serve refuses more.
- `backpressure_config.status_code` (`429`): The status of that refusal. Keep 429: the control plane reads it as "no capacity, nothing started".
- `backpressure_config.retry_after_s` (`5`): The `Retry-After` of that refusal.
- `autoscaling_config.min_replicas` (`0`), `autoscaling_config.max_replicas` (`4`), `autoscaling_config.target_ongoing_requests` (`2`).
- `ray_actor_options.num_cpus` (`8`), `ray_actor_options.memory` (`12884901888`, 12 GiB): What one replica reserves.

`pipelineRunner.userConfig` becomes the replica's `user_config`, together with `sharedStorageRoots`. Unknown keys are refused, and a change reconfigures the running replicas:

- `num_threads` (chart 8, code 2): Threads reading tiles, per run.
- `max_concurrent_tasks` (chart 16, code 4): Tiles in flight per run. A run raises it to its largest model's `batching.max_size`.
- `model_wait_seconds` (60, not set by the chart): How long a run waits for each model to answer `describe()` before the job goes back to the queue.

## 4. Cluster and Worker Resources

Worker groups are defined under `deploy/helm/environments/<environment>/workers/` and referenced by the `workers` value.

### Default Worker Profiles

The chart has no default workers: each environment brings its own files. The example environments define two profiles:

- `cpu-workers`: CPU worker profile for the pipeline runner and CPU-only models.
- `gpu-workers`: GPU worker profile (one GPU per worker).

Write your own files for the resources and scheduling behavior you need (for example GPU class, memory envelope, node selectors, tolerations, or custom network/proxy constraints). The [Deployment Guide](deployment-guide.md#worker-groups) lists what each file must contain.

Example worker group:

```yaml
groupName: cpu-workers
replicas: 0
minReplicas: 0
maxReplicas: 10
rayStartParams:
  resources: {{ include "model-service.cpuWorkerRayResources" . }}
template:
  spec:
    containers:
      - name: ray-worker
        resources:
          requests:
            cpu: "4"
            memory: "8Gi"
          limits:
            cpu: "8"
            memory: "16Gi"
```

Sizing rule of thumb:

- Physical pod limits in Kubernetes must exceed total logical actor reservations plus Ray overhead.

Placement and storage values:

- `cpuWorkerResource.name` (`cpu_worker`), `perWorker` (`100`), `perReplica` (`1`): The Ray resource only CPU workers advertise, which keeps the pipeline runner and CPU-only models off GPU workers. Keep `perWorker / perReplica` above the sum of those replicas' `max_replicas`.
- `sharedStorageRoots` (`[]`): Directories a shared-storage request may name as its root. Empty refuses every such request.
- `tmpDir.size` (`32Gi`, required): Size of every CPU worker's `TMPDIR`, which holds stitched maps ([Deployment Guide](deployment-guide.md#local-disk-for-stitched-maps)).
- `storage.storageClassName` (required), `storage.tensorrtCacheSize` (`20Gi`), `storage.huggingfaceCacheSize` (`15Gi`): The claims' storage class and the two cache sizes.
- `storage.outputSize`, `storage.scratchSize` (unset): Set both to have the chart create the shared volume ([Deployment Guide](deployment-guide.md#step-2-create-or-update-the-environment)).

Images: `rayImage` (required, head and CPU workers) and `rayGpuImage` (GPU workers), each with `repository`, `tag` and `pullPolicy` (`IfNotPresent`).

## 5. Control Plane and Scheduler

- `controlPlane.image.repository`, `controlPlane.image.tag` (tag required): The control plane (`Dockerfile.control-plane`). The repository defaults to the maintainers' registry: always set it to yours.
- `controlPlane.replicas` (`2`): Control-plane pods.
- `controlPlane.sharedStorage.existingClaim` (required): The claim with the shared volume.
- `controlPlane.sharedStorage.mountPath` (`/mnt/data`): Where the control plane mounts it. Must equal the workers' mount path and lie within `sharedStorageRoots`.
- `controlPlane.rayServeOrigin` (`""`): Base URL of Ray Serve. Empty derives `http://<release>-serve-svc.<namespace>.svc.cluster.local:8000`.
- `controlPlane.resources` (requests `100m` / `128Mi`, limits `1` / `512Mi`).
- `postgres.image` (`docker.io/library/postgres:16-alpine`), `postgres.size` (`2Gi`), `postgres.resources` (requests `100m` / `256Mi`, limits `1` / `1Gi`), `postgres.storageClassName` (empty: `storage.storageClassName`): The scheduler's database. Prefer a block-storage class for it; a bound claim's class can't change, so choose before the first install.

Durations are seconds and may be fractional. A control plane with an invalid setting does not start.

- `controlPlane.leaseSeconds` (`300`), `workerPollSeconds` (`0.5`), `initialBackoffSeconds` (`5`), `maximumBackoffSeconds` (`300`): How long a lost pod's work waits, how often the scheduler looks for due work, and the retry backoff ([Cold Starts of Scheduled Runs](../architecture/queues-and-backpressure.md#cold-starts-of-scheduled-runs)).
- `controlPlane.processingAttempts` (`3`): Attempts at running a pipeline before the execution fails. A requeue for capacity spends none.
- `controlPlane.providerFinishAttempts` (`8`): Attempts at delivering a finished run's result, spanning several minutes of backoff.
- `controlPlane.defaultDeadlineSeconds` (`21600`, 6 h): Deadline of a scheduled execution that asks for none.
- `controlPlane.maximumDeadlineSeconds` (`86400`, 24 h): Longest deadline a caller may ask for.
- `controlPlane.perModelLimit` (`2`): Scheduled runs that may use one model at once, when its file sets no `serving.max_concurrent_runs`. Also the limit of a pipeline that calls no model.
- `controlPlane.maxConcurrentExecutions` (`4`): Attempts one control-plane pod runs at once, deliveries included.

Size `maxConcurrentExecutions`, summed over the control-plane pods, against what the runner accepts (`max_ongoing_requests + max_queued_requests` per replica, times `max_replicas`). Work claimed beyond that is refused and requeued, see [Queues and Backpressure](../architecture/queues-and-backpressure.md).

## 6. Secrets

Set these only in the environment's untracked `secrets.yaml`.

- `secrets.database.password`: PostgreSQL password, letters and digits only. Generated when left out.
- `secrets.database.providerContextKey`: The key that encrypts provider credentials at rest, URL-safe base64 of 32 bytes. Generated when left out.
- `secrets.huggingface.token` (required): Goes to the Secret `<release>-huggingface`, key `token`. Required even when no deployed model is gated; any non-empty value works then.
- `secrets.mlflow.username`, `secrets.mlflow.token`: With a username the chart creates `<release>-mlflow` (keys `username`, `token`), and the token is required.

The two database values are read on the first install only. Once `<release>-db` exists, its values win, and passing different ones fails the upgrade.

Worker files decide which worker gets which credential: `HF_TOKEN`, `MLFLOW_TRACKING_USERNAME`, `MLFLOW_TRACKING_PASSWORD`.

## 7. EMPAIA Settings

Everything in the chart's `empaia` block is ignored while `empaia.apiUrls` is empty. Each key is described by its comment in `deploy/helm/values.yaml`; the [Deployment Guide](deployment-guide.md#enable-empaia-optional) shows a minimal block, and [EMPAIA Integration](../architecture/empaia.md) explains how the provider uses them.

| Key | What it sets |
| --- | --- |
| `apiUrls` | App Service URLs that may receive job credentials. Empty turns EMPAIA off. |
| `workspaceRoot` | Where the control plane and the pipeline runner mount the workspace claim. |
| `workspaceClaim` | The claim the runner writes job outputs to and the control plane publishes from. Required with `apiUrls`. |
| `slideVolume.existingClaim`, `slideVolume.mountPath` | The installation's slide claim, mounted read-only where its slide service mounts it. A slide outside `mountPath` is refused. |
| `pixelmapDirectWrite.enabled`, `pixelmapDirectWrite.subPath` | Write pixelmap tiles straight into pixelmapd's store, a `subPath` of the slide claim, instead of uploading them. |
| `dnsSearches` | Extra DNS search domains, for short App Service host names from another namespace. |
| `marketplace.url` | The marketplace the apps are registered in. Empty: no registration. |
| `marketplace.organizationId` | The organization that owns the apps. |
| `marketplace.jesTarget` | This deployment's name in the installation's `JES_HTTP_TARGETS`, unique per installation. |
| `marketplace.mdsUrl` | The Medical Data Service whose preprocessing triggers the control plane keeps. Empty: triggers are left alone. |
| `marketplace.idpUrl`, `marketplace.clientId` | The identity provider and client for the marketplace's credentials. Empty `idpUrl`: no credentials. |
| `marketplace.existingSecret`, `marketplace.clientSecretKey` | The Kubernetes Secret, and its key (`client-secret` by default), holding the client secret. Create it in the namespace yourself; it is not in `secrets.yaml`. |

## Related Guides

- [Deployment Guide](deployment-guide.md)
- [Adding New Models](adding-models.md)
- [Optimization Guide](optimization-guide.md)
- [Troubleshooting](troubleshooting.md)
- [Architecture Overview](../architecture/overview.md)
