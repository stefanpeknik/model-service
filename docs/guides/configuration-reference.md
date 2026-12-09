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

A patch holds only the keys that differ on that cluster. Mappings merge key by key, any other value replaces, and `null` removes a key ([Adding New Models](adding-models.md#environment-patches)). A patch without a base file fails the render and the catalog load. `uv run pytest tests/catalog` checks every patch.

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

- `loader`: Where the weights come from (`mlflow`, `huggingface`).
- `runtime`: What runs them (`onnx`, `timm`) and its options.
- `pre`, `post`: Transforms before and after the runtime.
- `input`, `output`: What the model takes and returns. Every call is checked against them.
- `batching`, `resources`, `serving`: See [3. Deployment-Level Tuning](#3-deployment-level-tuning).

The chart renders the file, after the environment's patch, into an application of the generic model host (`model-service.modelApplication` in `templates/_helpers.tpl`):

- `name`, `route_prefix`: `<id>`, `/<id>`.
- `import_path`: `model_service.model_host.serve:app` for every model.
- `deployments[0].name`: `Model`.
- `runtime_env.config.setup_timeout_seconds`: `modelSettings.setupTimeoutSeconds`, when set.
- `user_config`: `{id, declaration, cache_root}`: the ID, the model document after the patch, and `modelSettings.cacheRoot`. A change reconfigures the running replicas, which load the model again.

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
- `batching.max_size`, `batching.wait_s`: The largest batch the runtime gets, and how long the model host waits for more tiles before it runs a smaller one. The host batches itself; these are not Serve options.
- `serving.max_concurrent_runs`: Scheduled pipeline runs that may use the model at once. Default `controlPlane.perModelLimit`. The control plane counts these; it is not a Serve option.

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
- Keep `downscale_delay_s` higher to avoid frequent scale up/down oscillation. Keep it at least twice `controlPlane.maximumBackoffSeconds`, so a replica that came up is still there when a requeued run returns.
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

They are examples for other clusters, with that cluster's registry, proxy, claims and GPU type. Write your own files for the resources and scheduling behavior you need (for example GPU class, memory envelope, node selectors, tolerations, or custom network/proxy constraints). The [Deployment Guide](deployment-guide.md#worker-groups) lists what each file must contain.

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

- `cpuWorkerResource.name` (`cpu_worker`): A Ray custom resource only CPU worker groups advertise. The pipeline runner and every model without a GPU request it, so Ray never places them on a GPU worker.
- `cpuWorkerResource.perWorker` (`100`), `cpuWorkerResource.perReplica` (`1`): What one CPU worker advertises and one CPU-only replica requests. Keep `perWorker / perReplica` above the sum of those replicas' `max_replicas`.
- `sharedStorageRoots` (`[]`): Directories a shared-storage request may name as its root. Empty refuses every such request.
- `tmpDir.size` (`32Gi`, required): Size limit of every CPU worker's `TMPDIR`, which holds stitched maps ([Deployment Guide](deployment-guide.md#local-disk-for-stitched-maps)).
- `storage.storageClassName` (required): Storage class of every claim the chart creates.
- `storage.tensorrtCacheSize` (`20Gi`), `storage.huggingfaceCacheSize` (`15Gi`): Sizes of `<release>-trt-cache` and `<release>-hf-cache`.
- `storage.outputSize`, `storage.scratchSize` (unset): When `outputSize` is set, the chart creates `<release>-full-wsi-outputs` and `<release>-full-wsi-scratch`. Set both, and set `controlPlane.sharedStorage.existingClaim` to `<release>-full-wsi-outputs`.

Images:

- `rayImage.repository`, `rayImage.tag` (required): The Ray head and CPU workers (`Dockerfile.ray-cpu`).
- `rayGpuImage.repository`, `rayGpuImage.tag`: GPU workers (`Dockerfile.ray-gpu`). Required by the worker files that name them.
- Each has a `pullPolicy` (`IfNotPresent`).

## 5. Control Plane and Scheduler

- `controlPlane.image.repository`, `controlPlane.image.tag` (tag required): The control plane (`Dockerfile.control-plane`). Set the repository to your registry's copy.
- `controlPlane.replicas` (`2`): Control-plane pods. Each runs its own scheduler worker.
- `controlPlane.sharedStorage.existingClaim` (required): The claim with the shared volume.
- `controlPlane.sharedStorage.mountPath` (`/mnt/data`): Where the control plane mounts it. Must equal the workers' mount path and lie within `sharedStorageRoots`.
- `controlPlane.rayServeOrigin` (`""`): Base URL of Ray Serve. Empty derives `http://<release>-serve-svc.<namespace>.svc.cluster.local:8000`.
- `controlPlane.resources` (requests `100m` / `128Mi`, limits `1` / `512Mi`).
- `postgres.image` (`docker.io/library/postgres:16-alpine`), `postgres.size` (`2Gi`), `postgres.resources` (requests `100m` / `256Mi`, limits `1` / `1Gi`): The scheduler's database.

Each scheduler value becomes the control plane's environment variable of the same name in upper snake case: `controlPlane.leaseSeconds` sets `LEASE_SECONDS`. Durations are seconds and may be fractional. A control plane with an invalid setting does not start.

- `controlPlane.leaseSeconds` (`300`): How long a claim on an execution's work holds without renewal, so how long a lost pod's work waits.
- `controlPlane.workerPollSeconds` (`0.5`): How often the scheduler looks for due work and expired leases.
- `controlPlane.processingAttempts` (`3`): Attempts at running a pipeline before the execution fails. A requeue for capacity spends none.
- `controlPlane.providerFinishAttempts` (`8`): Attempts at delivering a finished run's result, spanning several minutes of backoff.
- `controlPlane.initialBackoffSeconds` (`5`): Wait before the first retry.
- `controlPlane.maximumBackoffSeconds` (`300`): Upper bound of the wait. Keep it at most half of every Serve deployment's `downscale_delay_s` (Ray's default is 600).
- `controlPlane.defaultDeadlineSeconds` (`21600`, 6 h): Deadline of a scheduled execution that asks for none.
- `controlPlane.maximumDeadlineSeconds` (`86400`, 24 h): Longest deadline a caller may ask for.
- `controlPlane.perModelLimit` (`2`): Scheduled runs that may use one model at once, when its file sets no `serving.max_concurrent_runs`. Also the limit of a pipeline that calls no model.
- `controlPlane.maxConcurrentExecutions` (`4`): Attempts one control-plane pod runs at once, deliveries included.

Size `maxConcurrentExecutions`, summed over the control-plane pods, against what the runner accepts (`max_ongoing_requests + max_queued_requests` per replica, times `max_replicas`). Work claimed beyond that is refused and requeued, see [Queues and Backpressure](../architecture/queues-and-backpressure.md).

Environment variables set by the chart from something other than a value of the same name:

- `DATABASE_URL`, `PROVIDER_CONTEXT_KEY`: From the Secret `<release>-db`.
- `RAY_SERVE_ORIGIN`: `controlPlane.rayServeOrigin`, or the derived Service address.
- `MODEL_CATALOG_DIR`: Fixed to `/etc/model-service`, where the catalog ConfigMap is mounted.
- `SHARED_STORAGE_ROOTS`: `sharedStorageRoots`, as a JSON list.

Not set by the chart. To change one, add it to the `env` list in `templates/control-plane-deployment.yaml`:

- `DATABASE_POOL_SIZE` (20): Connections one control-plane pod keeps to PostgreSQL.
- `RUNNER_READY_SECONDS` (60): How long a dispatch waits for `GET /pipelines/ready` before it requeues the job.
- `CATALOG_RELOAD_SECONDS` (10): How often the control plane checks the mounted catalog, and EMPAIA registration its apps, for changes.
- `EMPAIA_APP_SERVICE_TIMEOUT_SECONDS` (60): Timeout of each App Service, marketplace and Medical Data Service call.

Without the chart, two code defaults differ: `PROVIDER_FINISH_ATTEMPTS` is 3 and `PER_MODEL_LIMIT` is 1.

## 6. Secrets

Set these only in the environment's untracked `secrets.yaml`.

- `secrets.database.password`: PostgreSQL password, letters and digits only. Generated when left out.
- `secrets.database.providerContextKey`: The key that encrypts provider credentials at rest, URL-safe base64 of 32 bytes. Generated when left out.
- `secrets.huggingface.token` (required): Goes to the Secret `<release>-huggingface`, key `token`. Required even when no deployed model is gated; any non-empty value works then.
- `secrets.mlflow.username`, `secrets.mlflow.token`: With a username the chart creates `<release>-mlflow` (keys `username`, `token`), and the token is required.

The two database values are read on the first install only. Once `<release>-db` exists (keys `postgres-password`, `database-url`, `provider-context-key`), its values win, and passing different ones fails the upgrade.

Worker files decide which worker gets which credential: `HF_TOKEN`, `MLFLOW_TRACKING_USERNAME`, `MLFLOW_TRACKING_PASSWORD`.

## 7. EMPAIA Settings

Everything in the chart's `empaia` block is ignored while `empaia.apiUrls` is empty. The variable each value sets is in parentheses. How the provider uses them is in [EMPAIA Integration](../architecture/empaia.md).

- `empaia.apiUrls` (`EMPAIA_API_URLS`, default `[]`): App Service URLs that may receive a job's credentials. A job naming another URL is refused.
- `empaia.workspaceRoot` (`EMPAIA_WORKSPACE_ROOT`, default `/mnt/model-service-executions`): Where job inputs are linked and outputs written before publication.
- `empaia.workspaceClaim` (required with `apiUrls`): A claim shared by the control plane and the workers, mounted at `workspaceRoot`.
- `empaia.slideVolume.existingClaim`: The claim that holds the installation's slides, mounted read-only.
- `empaia.slideVolume.mountPath` (`EMPAIA_SLIDE_ROOT`, required with a claim): The path at which the installation's slide service sees its slides. A slide outside it is refused.
- `empaia.pixelmapDirectWrite.enabled` (`PIXELMAP_DIRECT_WRITE_ENABLED`, `PIXELMAP_DIRECT_WRITE_DATA_PATH`, default `false`): The control plane writes pixelmap tiles into the installation's pixelmap store on the slide claim instead of uploading them. Its pod then runs as UID 1000 without an `fsGroup` and mounts the claim read-write.
- `empaia.pixelmapDirectWrite.subPath` (required when enabled): The pixelmap store's directory inside the slide claim.
- `empaia.dnsSearches` (default `[]`): Extra DNS search domains, for short App Service host names from another namespace.
- `empaia.marketplace.url` (`EMPAIA_MARKETPLACE_URL`): The marketplace to register apps in. Empty: no registration.
- `empaia.marketplace.organizationId` (`EMPAIA_ORGANIZATION_ID`, required with a URL): The organization that owns the apps.
- `empaia.marketplace.jesTarget` (`EMPAIA_JES_TARGET`, default `model-service`): This deployment's name among the Job Execution Service's HTTP targets. It marks the apps and triggers this deployment owns, so it must be unique per installation.
- `empaia.marketplace.mdsUrl` (`EMPAIA_MDS_URL`): The Medical Data Service, where preprocessing triggers are kept. Empty leaves triggers alone. Needs a marketplace URL.
- `empaia.marketplace.idpUrl` (`EMPAIA_IDP_URL`): Identity provider for client credentials. Empty sends requests without `Authorization`.
- `empaia.marketplace.clientId` (`EMPAIA_CLIENT_ID`, required with `idpUrl`).
- `empaia.marketplace.existingSecret`, `empaia.marketplace.clientSecretKey` (`EMPAIA_CLIENT_SECRET`, secret required with `idpUrl`, key default `client-secret`): An existing Secret holding the client secret.

The control plane gets every variable. Worker files include the helpers `model-service.empaiaEnv` (gives the runner `EMPAIA_API_URLS`, `EMPAIA_WORKSPACE_ROOT` and `EMPAIA_SLIDE_ROOT`), `model-service.slideVolumeMount`, `model-service.slideVolume` and `model-service.empaiaDns`, and mount the workspace claim themselves.

## 8. Fixed in the Templates

These have no value. Changing one means editing the template.

- `templates/rayservice.yaml`: Ray 2.58.0; an idle worker pod is removed after 60 s; the head has 1 CPU and 4 GiB and runs no Ray tasks; the head's `HTTPS_PROXY` is a site proxy, so change or remove it for your network; Ray's thread pools are capped on the head and workers (`rayThreadEnv` in `templates/_helpers.tpl`); Serve logs JSON without an access log.
- Pod identities: Ray pods run as UID 1000 (`templates/rayservice.yaml` and the worker files), the control plane as UID 10001 with group 1000 (`templates/control-plane-deployment.yaml`), PostgreSQL as UID 70 (`templates/postgres.yaml`).
- `templates/control-plane-deployment.yaml`: Readiness `/readyz`, liveness `/healthz`; rolling update, one extra pod, none unavailable.
- `templates/postgres.yaml`: Database name and user `model_service`.

## Related Guides

- [Deployment Guide](deployment-guide.md)
- [Adding New Models](adding-models.md)
- [Optimization Guide](optimization-guide.md)
- [Troubleshooting](troubleshooting.md)
- [Architecture Overview](../architecture/overview.md)
