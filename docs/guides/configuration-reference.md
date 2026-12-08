# Configuration Reference

Every setting an operator can change, with its default. To install with them, see the [Deployment Guide](deployment-guide.md).

## Where Settings Live

- Catalog files (`catalog/models/<id>.yaml`, `catalog/pipelines/<id>.yaml`): what a model or pipeline is, on every cluster. Keys are in the generated [models](../reference/models.md), [pipelines](../reference/pipelines.md) and [components](../reference/components.md) references.
- [Environment patches](#environment-patches): the keys of a catalog file that differ on one cluster.
- Chart values (`deploy/helm/values.yaml` for defaults, the environment's `values.yaml` and `secrets.yaml`): what the release deploys and with which limits.
- Worker files (the environment's `workers/<name>.yaml`): the Ray worker groups, see the [Deployment Guide](deployment-guide.md#worker-groups).

## Chart Values

Defaults are those of `deploy/helm/values.yaml`. "Required" means the render fails without a value.

### What to Deploy

- `environment` (required): the folder under `deploy/helm/environments/` this release uses.
- `models` (`["*"]`): every file in `catalog/models/`, or a list of IDs.
- `pipelines` (`["*"]`): the same for `catalog/pipelines/`. With none, the pipeline runner is not rendered.
- `workers` (`[]`): file names (without `.yaml`) in the environment's `workers/` folder.

### Images

- `rayImage.repository`, `rayImage.tag` (required): the Ray head and CPU workers (`Dockerfile.ray-cpu`).
- `rayGpuImage.repository`, `rayGpuImage.tag`: GPU workers (`Dockerfile.ray-gpu`). Required by the worker files that name it.
- `controlPlane.image.repository`, `controlPlane.image.tag` (tag required): the control plane (`Dockerfile.control-plane`). Set the repository to `<registry>/model-service-control-plane`.
- `postgres.image` (`docker.io/library/postgres:16-alpine`): the scheduler's database.

Each of the first three also has a `pullPolicy` (`IfNotPresent`).

### Models

- `modelSettings.cacheRoot` (`/mnt/cache/trt_cache`, required): where a model's runtime keeps what it compiles, below `<cacheRoot>/<id>/<first 12 hex digits of the digest>`. Must be on a volume the model workers mount.
- `modelSettings.setupTimeoutSeconds` (`1800`): limit on setting up each model application's `runtime_env`. Empty leaves Ray's default of 600.
- `modelSettings.env` (`{HF_HOME: /mnt/huggingface_cache}`): environment variables of every model replica. An environment adds its own, typically `MLFLOW_TRACKING_URI`.

Per-model settings are in the model's file or its patch, see [From a Model File to a Serve Application](#from-a-model-file-to-a-serve-application).

### Pipeline Runner

`pipelineRunner.deployment` is passed to Ray Serve as the options of the `PipelineRunner` deployment. Any other Serve deployment option can be added there, and Helm keeps the defaults an environment does not name.

- `max_ongoing_requests` (`4`): runs one replica executes at once.
- `max_queued_requests` (`4`): runs waiting for a replica before Serve refuses more.
- `backpressure_config.status_code` (`429`): the status of that refusal. Keep 429: the control plane reads it as "no capacity, nothing started".
- `backpressure_config.retry_after_s` (`5`): the `Retry-After` of that refusal.
- `autoscaling_config.min_replicas` (`0`), `autoscaling_config.max_replicas` (`4`).
- `autoscaling_config.target_ongoing_requests` (`2`): runs per replica the autoscaler aims for.
- `ray_actor_options.num_cpus` (`8`), `ray_actor_options.memory` (`12884901888`, 12 GiB): what one replica reserves.

`pipelineRunner.userConfig` (`{num_threads: 8, max_concurrent_tasks: 16}`) is the replica's [`user_config`](#pipeline-runner-user_config).

### Placement and Storage

- `cpuWorkerResource.name` (`cpu_worker`): a Ray custom resource only CPU worker groups advertise. The pipeline runner and every model without a GPU request it, so Ray never places them on a GPU worker.
- `cpuWorkerResource.perWorker` (`100`), `cpuWorkerResource.perReplica` (`1`): what one CPU worker advertises and one CPU-only replica requests. Keep `perWorker / perReplica` above the sum of those replicas' `max_replicas`.
- `sharedStorageRoots` (`[]`): directories a shared-storage request may name as its root. Empty refuses every such request.
- `tmpDir.size` (`32Gi`, required): size limit of every CPU worker's `TMPDIR`, which holds stitched maps ([Deployment Guide](deployment-guide.md#local-disk-for-stitched-maps)).
- `storage.storageClassName` (required): storage class of every claim the chart creates.
- `storage.tensorrtCacheSize` (`20Gi`), `storage.huggingfaceCacheSize` (`15Gi`): sizes of `<release>-trt-cache` and `<release>-hf-cache`.
- `storage.outputSize`, `storage.scratchSize` (unset): when `outputSize` is set, the chart creates `<release>-full-wsi-outputs` and `<release>-full-wsi-scratch`. Set both.
- `postgres.size` (`2Gi`): size of the database claim.
- `postgres.resources` (requests `100m` / `256Mi`, limits `1` / `1Gi`).

### Control Plane

- `controlPlane.replicas` (`2`): control-plane pods. Each runs its own scheduler worker.
- `controlPlane.sharedStorage.existingClaim` (required): the claim with the shared volume.
- `controlPlane.sharedStorage.mountPath` (`/mnt/data`): where the control plane mounts it. Must equal the workers' mount path and lie within `sharedStorageRoots`.
- `controlPlane.rayServeOrigin` (`""`): base URL of Ray Serve. Empty derives `http://<release>-serve-svc.<namespace>.svc.cluster.local:8000`.
- `controlPlane.resources` (requests `100m` / `128Mi`, limits `1` / `512Mi`).

### Scheduler

Each value becomes the control plane's environment variable of the same name in upper snake case: `controlPlane.leaseSeconds` sets `LEASE_SECONDS`. Durations are seconds and may be fractional. A control plane with an invalid setting does not start.

- `controlPlane.leaseSeconds` (`300`): how long a claim on an execution's work holds without renewal, so how long a lost pod's work waits.
- `controlPlane.workerPollSeconds` (`0.5`): how often the scheduler looks for due work and expired leases.
- `controlPlane.processingAttempts` (`3`): attempts at running a pipeline before the execution fails. A requeue for capacity spends none.
- `controlPlane.providerFinishAttempts` (`8`): attempts at delivering a finished run's result, spanning several minutes of backoff.
- `controlPlane.initialBackoffSeconds` (`5`): wait before the first retry.
- `controlPlane.maximumBackoffSeconds` (`300`): upper bound of the wait. Keep it at most half of every Serve deployment's `downscale_delay_s` (Ray's default is 600).
- `controlPlane.defaultDeadlineSeconds` (`21600`, 6 h): deadline of a scheduled execution that asks for none.
- `controlPlane.maximumDeadlineSeconds` (`86400`, 24 h): longest deadline a caller may ask for.
- `controlPlane.perModelLimit` (`2`): scheduled runs that may use one model at once, when its file sets no `serving.max_concurrent_runs`. Also the limit of a pipeline that calls no model.
- `controlPlane.maxConcurrentExecutions` (`4`): attempts one control-plane pod runs at once, deliveries included.

Size `maxConcurrentExecutions`, summed over the control-plane pods, against what the runner accepts (`max_ongoing_requests + max_queued_requests` per replica, times `max_replicas`). Work claimed beyond that is refused and requeued, see [Queues and Backpressure](../architecture/queues-and-backpressure.md).

### Secrets

Set these only in the environment's untracked `secrets.yaml`.

- `secrets.database.password`: PostgreSQL password, letters and digits only. Generated when left out.
- `secrets.database.providerContextKey`: the key that encrypts provider credentials at rest, URL-safe base64 of 32 bytes. Generated when left out.
- `secrets.huggingface.token` (required): goes to the Secret `<release>-huggingface`, key `token`.
- `secrets.mlflow.username`, `secrets.mlflow.token`: with a username the chart creates `<release>-mlflow` (keys `username`, `token`), and the token is required.

The two database values are read on the first install only. Once `<release>-db` exists (keys `postgres-password`, `database-url`, `provider-context-key`), its values win, and passing different ones fails the upgrade.

Worker files decide which worker gets which credential: `HF_TOKEN`, `MLFLOW_TRACKING_USERNAME`, `MLFLOW_TRACKING_PASSWORD`.

## Environment Variables Without a Chart Value

Set by the chart from something other than a value of the same name:

- `DATABASE_URL`, `PROVIDER_CONTEXT_KEY`: from the Secret `<release>-db`.
- `RAY_SERVE_ORIGIN`: `controlPlane.rayServeOrigin`, or the derived Service address.
- `MODEL_CATALOG_DIR`: fixed to `/etc/model-service`, where the catalog ConfigMap is mounted.
- `SHARED_STORAGE_ROOTS`: `sharedStorageRoots`, as a JSON list.

Not set by the chart. To change one, add it to the `env` list in `deploy/helm/templates/control-plane-deployment.yaml`:

- `DATABASE_POOL_SIZE` (20): connections one control-plane pod keeps to PostgreSQL.
- `RUNNER_READY_SECONDS` (60): how long a dispatch waits for `GET /pipelines/ready` before it requeues the job.
- `CATALOG_RELOAD_SECONDS` (10): how often the control plane checks the mounted catalog, and EMPAIA registration its apps, for changes.
- `EMPAIA_APP_SERVICE_TIMEOUT_SECONDS` (60): timeout of each App Service, marketplace and Medical Data Service call.

Without the chart, two code defaults differ: `PROVIDER_FINISH_ATTEMPTS` is 3 and `PER_MODEL_LIMIT` is 1.

## Pipeline Runner `user_config`

The chart renders `sharedStorageRoots` and everything under `pipelineRunner.userConfig` into it. Unknown keys are refused, and a change reconfigures the running replicas.

- `num_threads` (chart 8, code 2): threads reading tiles, per run.
- `max_concurrent_tasks` (chart 16, code 4): tiles in flight per run. A run raises it to its largest model's `batching.max_size`.
- `shared_storage_roots`: from `sharedStorageRoots`. Do not set it under `userConfig`.
- `model_wait_seconds` (60, not set by the chart): how long a run waits for each model to answer `describe()` before the job goes back to the queue.

## EMPAIA Settings

Everything in the chart's `empaia` block is ignored while `empaia.apiUrls` is empty. The variable each value sets is in parentheses. How the provider uses them is in [EMPAIA Integration](../architecture/empaia.md).

- `empaia.apiUrls` (`EMPAIA_API_URLS`, default `[]`): App Service URLs that may receive a job's credentials. A job naming another URL is refused.
- `empaia.workspaceRoot` (`EMPAIA_WORKSPACE_ROOT`, default `/mnt/model-service-executions`): where job inputs are linked and outputs written before publication.
- `empaia.workspaceClaim` (required with `apiUrls`): a claim shared by the control plane and the workers, mounted at `workspaceRoot`.
- `empaia.slideVolume.existingClaim`: the claim that holds the installation's slides, mounted read-only.
- `empaia.slideVolume.mountPath` (`EMPAIA_SLIDE_ROOT`, required with a claim): the path at which the installation's slide service sees its slides. A slide outside it is refused.
- `empaia.pixelmapDirectWrite.enabled` (`PIXELMAP_DIRECT_WRITE_ENABLED`, `PIXELMAP_DIRECT_WRITE_DATA_PATH`, default `false`): the control plane writes pixelmap tiles into the installation's pixelmap store on the slide claim instead of uploading them. Its pod then runs as UID 1000 without an `fsGroup` and mounts the claim read-write.
- `empaia.pixelmapDirectWrite.subPath` (required when enabled): the pixelmap store's directory inside the slide claim.
- `empaia.dnsSearches` (default `[]`): extra DNS search domains, for short App Service host names from another namespace.
- `empaia.marketplace.url` (`EMPAIA_MARKETPLACE_URL`): the marketplace to register apps in. Empty: no registration.
- `empaia.marketplace.organizationId` (`EMPAIA_ORGANIZATION_ID`, required with a URL): the organization that owns the apps.
- `empaia.marketplace.jesTarget` (`EMPAIA_JES_TARGET`, default `model-service`): this deployment's name among the Job Execution Service's HTTP targets. It marks the apps and triggers this deployment owns, so it must be unique per installation.
- `empaia.marketplace.mdsUrl` (`EMPAIA_MDS_URL`): the Medical Data Service, where preprocessing triggers are kept. Empty leaves triggers alone. Needs a marketplace URL.
- `empaia.marketplace.idpUrl` (`EMPAIA_IDP_URL`): identity provider for client credentials. Empty sends requests without `Authorization`.
- `empaia.marketplace.clientId` (`EMPAIA_CLIENT_ID`, required with `idpUrl`).
- `empaia.marketplace.existingSecret`, `empaia.marketplace.clientSecretKey` (`EMPAIA_CLIENT_SECRET`, secret required with `idpUrl`, key default `client-secret`): an existing Secret holding the client secret.

The control plane gets every variable. Worker files include the helpers `model-service.empaiaEnv` (gives the runner `EMPAIA_API_URLS`, `EMPAIA_WORKSPACE_ROOT` and `EMPAIA_SLIDE_ROOT`), `model-service.slideVolumeMount`, `model-service.slideVolume` and `model-service.empaiaDns`, and mount the workspace claim themselves.

## From a Model File to a Serve Application

The chart renders one Serve application per deployed model, from its catalog file after the environment's patch (`model-service.modelApplication` in `deploy/helm/templates/_helpers.tpl`).

- application `name`, `route_prefix`: `<id>`, `/<id>`
- `ray_actor_options.num_cpus`: `resources.cpus`, else 1
- `ray_actor_options.num_gpus`: `resources.gpus`, else 0
- `ray_actor_options.memory`: `resources.memory_gib` in bytes, required
- `ray_actor_options.resources`: the CPU marker resource, only for a model without a GPU
- `ray_actor_options.runtime_env.env_vars`: `modelSettings.env`
- `autoscaling_config.min_replicas`: `serving.min_replicas`, else 0
- `autoscaling_config.max_replicas`: `serving.max_replicas`, else 4
- `autoscaling_config.target_ongoing_requests`: `serving.target_ongoing_requests`, else half of `batching.max_size`, at least 1
- `autoscaling_config.downscale_delay_s`: `serving.downscale_delay_s`, else Ray's default
- `max_ongoing_requests`: `serving.max_ongoing_requests`, else 2 × `batching.max_size`
- `max_queued_requests`: `serving.max_queued_requests`, else 16 × `batching.max_size`
- `runtime_env.config.setup_timeout_seconds`: `modelSettings.setupTimeoutSeconds`, when set
- `user_config`: `{id, declaration, cache_root}`: the ID, the model document after the patch, and `modelSettings.cacheRoot`

`batching` and `serving.max_concurrent_runs` do not become Serve options: the model host batches tiles itself, and the scheduler counts runs ([Queues and Backpressure](../architecture/queues-and-backpressure.md)).

## Environment Patches

`deploy/helm/environments/<environment>/models/<id>.yaml` patches `catalog/models/<id>.yaml`, and likewise for `pipelines/`. A patch without a base file fails the render and the catalog load. The merge rules are in [Adding a Model](adding-models.md#per-environment-differences). `uv run pytest tests/catalog` checks every patch.

## Fixed in the Templates

These have no value. Changing one means editing the template.

- `templates/rayservice.yaml`: Ray 2.58.0; an idle worker pod is removed after 60 s; the head has 1 CPU and 4 GiB, runs no Ray tasks, and has a fixed `HTTPS_PROXY`; Ray's thread pools are capped on the head and workers (`rayThreadEnv` in `templates/_helpers.tpl`); Serve logs JSON without an access log.
- `templates/control-plane-deployment.yaml`: readiness `/readyz`, liveness `/healthz`; rolling update, one extra pod, none unavailable.
- `templates/postgres.yaml`: database name and user `model_service`.

## Related Guides

- [Deployment Guide](deployment-guide.md)
- [Troubleshooting](troubleshooting.md)
- [Queues and Backpressure](../architecture/queues-and-backpressure.md)
- [Adding a Model](adding-models.md): `batching`, `resources` and `serving` in a model file.
