# Configuration Reference

Every setting an operator can change, with its default and the file that
reads it. For how to install with them, see the
[Deployment Guide](deployment-guide.md).

## Where settings live

| Layer | File | Holds |
| --- | --- | --- |
| Catalog file | `catalog/models/<id>.yaml`, `catalog/pipelines/<id>.yaml` | What a model or pipeline is, true for every cluster. Keys are in the generated [models](../reference/models.md), [pipelines](../reference/pipelines.md) and [components](../reference/components.md) references. |
| Environment patch | `deploy/helm/environments/<environment>/models/<id>.yaml`, `…/pipelines/<id>.yaml` | The keys of a catalog file that differ on one cluster. |
| Chart values | `deploy/helm/values.yaml` (defaults), `deploy/helm/environments/<environment>/values.yaml`, `…/secrets.yaml` | What the release deploys and with which limits. |
| Worker files | `deploy/helm/environments/<environment>/workers/<name>.yaml` | The Ray worker groups: pod resources, volumes, environment variables. |
| Environment variables | set by the chart on the control plane | The control plane's settings (`SchedulerSettings`, `EmpaiaSettings`). |
| Serve `user_config` | rendered by the chart into the RayService | The pipeline runner's limits and each model's document. |

An operator edits the first four. The chart renders the last two from them.

## Chart values

Defaults are those of `deploy/helm/values.yaml`. "Required" means the render
fails without a value.

### What to deploy

| Value | Default | Meaning |
| --- | --- | --- |
| `environment` | `""`, required | The folder under `deploy/helm/environments/` whose patches and worker files this release uses. |
| `models` | `["*"]` | `["*"]` deploys every file in `catalog/models/`; a list of IDs deploys those. A listed ID without a file fails the render. |
| `pipelines` | `["*"]` | The same for `catalog/pipelines/`. A pipeline that calls a model the release does not deploy fails the render. With none, the pipeline runner is not rendered. |
| `workers` | `[]` | File names (without `.yaml`) in the environment's `workers/` folder, one per Ray worker group. A name without a file fails the render. |

### Images

| Value | Default | Meaning |
| --- | --- | --- |
| `rayImage.repository`, `rayImage.tag` | `""`, required | The image of the Ray head and of CPU workers (`Dockerfile.ray-cpu`). |
| `rayImage.pullPolicy` | `IfNotPresent` | |
| `rayGpuImage.repository`, `rayGpuImage.tag` | `""` | The image of GPU workers (`Dockerfile.ray-gpu`). Used, and required, by the worker files that name it. |
| `rayGpuImage.pullPolicy` | `IfNotPresent` | |
| `controlPlane.image.repository` | the project's registry | The control-plane image (`Dockerfile.control-plane`). Set it to your registry. |
| `controlPlane.image.tag` | `""`, required | |
| `controlPlane.image.pullPolicy` | `IfNotPresent` | |
| `postgres.image` | `docker.io/library/postgres:16-alpine` | The scheduler's database. |

### Models

| Value | Default | Meaning |
| --- | --- | --- |
| `modelSettings.cacheRoot` | `/mnt/cache/trt_cache`, required | Where a model's runtime keeps what it compiles, such as TensorRT engines: `<cacheRoot>/<id>/<first 12 hex digits of the digest>`. Must be on a volume the model workers mount. |
| `modelSettings.setupTimeoutSeconds` | `1800` | Limit on setting up each model application's `runtime_env`. Empty leaves Ray's own default of 600. |
| `modelSettings.env` | `{HF_HOME: /mnt/huggingface_cache}` | Environment variables every model replica gets (`runtime_env.env_vars`). An environment adds its own, typically `MLFLOW_TRACKING_URI`; Helm merges the mapping, so `HF_HOME` stays. |

Per-model settings (`batching`, `resources`, `serving`) are in the model's
catalog file or its patch, not in the values. See
[From a model file to a Serve application](#from-a-model-file-to-a-serve-application).

### Pipeline runner

`pipelineRunner.deployment` is passed to Ray Serve as the options of the
`PipelineRunner` deployment. The chart adds the CPU marker resource to its
`ray_actor_options.resources`.

| Value | Default | Meaning |
| --- | --- | --- |
| `pipelineRunner.deployment.max_ongoing_requests` | `4` | Runs one replica executes at once. |
| `pipelineRunner.deployment.max_queued_requests` | `4` | Runs waiting for a replica before Serve refuses more. |
| `pipelineRunner.deployment.backpressure_config.status_code` | `429` | The status of that refusal. Keep 429: the control plane reads it as "no capacity, nothing started". |
| `pipelineRunner.deployment.backpressure_config.retry_after_s` | `5` | The `Retry-After` of that refusal. |
| `pipelineRunner.deployment.autoscaling_config.min_replicas` | `0` | |
| `pipelineRunner.deployment.autoscaling_config.max_replicas` | `4` | |
| `pipelineRunner.deployment.autoscaling_config.target_ongoing_requests` | `2` | Runs per replica the autoscaler aims for. |
| `pipelineRunner.deployment.ray_actor_options.num_cpus` | `8` | CPUs one replica reserves. |
| `pipelineRunner.deployment.ray_actor_options.memory` | `12884901888` (12 GiB) | Memory one replica reserves, in bytes. |
| `pipelineRunner.userConfig` | `{num_threads: 8, max_concurrent_tasks: 16}` | The replica's [`user_config`](#pipeline-runner-user_config). |

Any other Ray Serve deployment option can be added under
`pipelineRunner.deployment`, for example
`autoscaling_config.downscale_delay_s`. An environment that sets
`pipelineRunner.deployment` keeps the defaults it does not name: Helm merges
mappings key by key.

### Placement and storage

| Value | Default | Meaning |
| --- | --- | --- |
| `cpuWorkerResource.name` | `cpu_worker` | A Ray custom resource that only CPU worker groups advertise. The pipeline runner and every model without a GPU request it, so Ray never places them on a GPU worker's free CPUs. |
| `cpuWorkerResource.perWorker` | `100` | How much of it one CPU worker advertises. |
| `cpuWorkerResource.perReplica` | `1` | How much one CPU-only replica requests. `perWorker / perReplica` caps such replicas on one worker; keep it above the sum of their `max_replicas`. |
| `sharedStorageRoots` | `[]` | Directories a shared-storage request may name as its root. Given to the control plane and to the runner. Empty refuses every such request. |
| `tmpDir.size` | `32Gi`, required | Size limit of the `emptyDir` that is every CPU worker's `TMPDIR`. It holds stitched maps ([Deployment Guide](deployment-guide.md#local-disk-for-stitched-maps)). |
| `storage.storageClassName` | `""`, required | Storage class of every claim the chart creates. |
| `storage.tensorrtCacheSize` | `20Gi` | Size of `<release>-trt-cache`. |
| `storage.huggingfaceCacheSize` | `15Gi` | Size of `<release>-hf-cache`. |
| `storage.outputSize` | unset | When set, the chart creates `<release>-full-wsi-outputs` of this size and `<release>-full-wsi-scratch`. |
| `storage.scratchSize` | unset | Size of the scratch claim. Set it whenever `outputSize` is set. |
| `postgres.size` | `2Gi` | Size of the database claim. |
| `postgres.resources` | requests `100m` / `256Mi`, limits `1` / `1Gi` | The database pod's resources. |

### Control plane

| Value | Default | Meaning |
| --- | --- | --- |
| `controlPlane.replicas` | `2` | Control-plane pods. Each runs its own scheduler worker; they share the database. |
| `controlPlane.sharedStorage.existingClaim` | `""`, required | The claim with the shared volume. Shared-storage runs deliver their outputs there. |
| `controlPlane.sharedStorage.mountPath` | `/mnt/data` | Where the control plane mounts it. Must equal the workers' mount path, and lie within `sharedStorageRoots` for requests to name it. |
| `controlPlane.rayServeOrigin` | `""` | Base URL of Ray Serve. Empty derives `http://<release>-serve-svc.<namespace>.svc.cluster.local:8000`. |
| `controlPlane.resources` | requests `100m` / `128Mi`, limits `1` / `512Mi` | |
| `controlPlane.leaseSeconds` … `controlPlane.maxConcurrentExecutions` | see the next table | Scheduler settings, each one environment variable. |

### Secrets

Set these only in the environment's untracked `secrets.yaml`.

| Value | Required | Meaning |
| --- | --- | --- |
| `secrets.database.password` | no | PostgreSQL password, letters and digits only. Read on the first install; generated when left out. |
| `secrets.database.providerContextKey` | no | The key that encrypts provider credentials at rest: URL-safe base64 of 32 bytes. Read on the first install; generated when left out. |
| `secrets.huggingface.token` | yes | Goes to the Secret `<release>-huggingface`, key `token`. |
| `secrets.mlflow.username`, `secrets.mlflow.token` | no | With a username the chart creates `<release>-mlflow` (keys `username`, `token`), and the token is then required. |

Once `<release>-db` exists, its values win. Passing a different password or
key fails the upgrade with a message that tells you to remove it. The Secret
has three keys: `postgres-password`, `database-url` and
`provider-context-key`.

The chart only creates the Secrets. Worker files decide which worker gets
which credential as an environment variable: `HF_TOKEN`,
`MLFLOW_TRACKING_USERNAME`, `MLFLOW_TRACKING_PASSWORD`.

### EMPAIA

See [EMPAIA settings](#empaia-settings).

## Control-plane environment variables

Read by `SchedulerSettings`
(`src/model_service/control_plane/scheduler/settings.py`). Names are
case-sensitive. The chart sets each from the value shown; where the chart's
default differs from the code's, both are given.

| Variable | Chart value | Code default | Chart default | Meaning |
| --- | --- | --- | --- | --- |
| `DATABASE_URL` | from Secret `<release>-db` | required | | PostgreSQL URL of the scheduler's database. |
| `PROVIDER_CONTEXT_KEY` | from Secret `<release>-db` | required | | Key for provider credentials stored with an execution. |
| `RAY_SERVE_ORIGIN` | `controlPlane.rayServeOrigin` | required | derived, see above | Where runs and route checks are sent. |
| `MODEL_CATALOG_DIR` | fixed | `/etc/model-service` | `/etc/model-service` | Where the catalog ConfigMap is mounted. |
| `SHARED_STORAGE_ROOTS` | `sharedStorageRoots` | empty | `[]` | Allowed shared-storage roots, as a JSON list. |
| `LEASE_SECONDS` | `controlPlane.leaseSeconds` | 300 | 300 | How long a claim on an execution's work holds without renewal. A control plane renews every third of it. After a lost pod, the work is taken over when the lease expires. |
| `WORKER_POLL_SECONDS` | `controlPlane.workerPollSeconds` | 0.5 | 0.5 | How often the scheduler looks for due work and recovers expired leases. |
| `PROCESSING_ATTEMPTS` | `controlPlane.processingAttempts` | 3 | 3 | Attempts at running a pipeline before the execution fails. A requeue for capacity spends none. |
| `PROVIDER_FINISH_ATTEMPTS` | `controlPlane.providerFinishAttempts` | 3 | **8** | Attempts at delivering a finished run's result. The chart's 8 spans several minutes of backoff, so a short outage of the receiving service does not lose a result. |
| `INITIAL_BACKOFF_SECONDS` | `controlPlane.initialBackoffSeconds` | 5 | 5 | Wait before the first retry. |
| `MAXIMUM_BACKOFF_SECONDS` | `controlPlane.maximumBackoffSeconds` | 300 | 300 | Upper bound of the wait. Must not be below the initial backoff. Keep it at most half of every Serve deployment's `downscale_delay_s` (Ray's default is 600 s), so a replica that came up for a requeued job is still there when the job returns. |
| `DEFAULT_DEADLINE_SECONDS` | `controlPlane.defaultDeadlineSeconds` | 21600 (6 h) | 21600 | Deadline of a scheduled execution that asks for none. |
| `MAXIMUM_DEADLINE_SECONDS` | `controlPlane.maximumDeadlineSeconds` | 86400 (24 h) | 86400 | Longest deadline a caller may ask for. Must not be below the default. |
| `PER_MODEL_LIMIT` | `controlPlane.perModelLimit` | 1 | **2** | Scheduled runs that may use one model at once, for a model whose file sets no `serving.max_concurrent_runs`. Also the limit of a pipeline that calls no model. |
| `MAX_CONCURRENT_EXECUTIONS` | `controlPlane.maxConcurrentExecutions` | 4 | 4 | Attempts one control-plane pod runs at once, counting pipeline runs and result deliveries. |
| `DATABASE_POOL_SIZE` | not set | 20 | | Connections one control-plane pod keeps to PostgreSQL. |
| `RUNNER_READY_SECONDS` | not set | 60 | | How long a dispatch waits for `GET /pipelines/ready` before it requeues the job. |
| `CATALOG_RELOAD_SECONDS` | not set | 10 | | How often the control plane looks at the mounted catalog for changes. EMPAIA registration looks for changed apps at the same interval. |

The three variables the chart does not set have no chart value. Changing one
means adding it to the `env` list in
`deploy/helm/templates/control-plane-deployment.yaml`.

All durations are seconds and may be fractional. A control plane with an
invalid setting does not start.

Size `maxConcurrentExecutions`, summed over the control-plane pods, against
what the runner accepts (`max_ongoing_requests + max_queued_requests` per
replica, times `max_replicas`). Work claimed beyond that is refused by the
runner and requeued. [Queues and Backpressure](../architecture/queues-and-backpressure.md)
has the whole picture.

## Pipeline runner `user_config`

Read by `ReplicaSettings` (`src/model_service/pipeline_runner/settings.py`).
The chart renders `sharedStorageRoots` and everything under
`pipelineRunner.userConfig` into it. Unknown keys are refused, and a changed
`user_config` reconfigures the running replicas.

| Key | Code default | Chart default | Meaning |
| --- | --- | --- | --- |
| `num_threads` | 2 | 8 | Threads reading tiles, per run. |
| `max_concurrent_tasks` | 4 | 16 | Tiles in flight per run, at least. A run raises it to its largest model `batching.max_size`, so one run can fill a batch. |
| `shared_storage_roots` | empty | from `sharedStorageRoots` | Roots a shared-storage request may name. Do not set it under `userConfig`. |
| `model_wait_seconds` | 60 | not set | How long a run waits for each model to answer `describe()` before the job goes back to the queue. |

The runner also reads the `EMPAIA_*` variables from its pod's environment.

## EMPAIA settings

The chart's `empaia` block turns the provider on and mounts what it needs.
Everything in it is ignored while `empaia.apiUrls` is empty.

| Value | Default | Sets | Meaning |
| --- | --- | --- | --- |
| `empaia.apiUrls` | `[]` | `EMPAIA_API_URLS` | App Service URLs that may receive a job's credentials. A job naming another URL is refused. Empty refuses every EMPAIA job. |
| `empaia.workspaceRoot` | `/mnt/model-service-executions` | `EMPAIA_WORKSPACE_ROOT` | Where job inputs are linked and outputs written before publication. |
| `empaia.workspaceClaim` | `""`, required with `apiUrls` | volume | A claim shared by the control plane and the workers, mounted at `workspaceRoot`. The runner writes there and the control plane publishes from there. |
| `empaia.slideVolume.existingClaim` | `""` | volume | The claim that holds the installation's slides. Mounted read-only. |
| `empaia.slideVolume.mountPath` | `""`, required with a claim | `EMPAIA_SLIDE_ROOT` | Where to mount it: the path at which the installation's slide service sees its slides. A slide outside it is refused. |
| `empaia.pixelmapDirectWrite.enabled` | `false` | `PIXELMAP_DIRECT_WRITE_ENABLED`, `PIXELMAP_DIRECT_WRITE_DATA_PATH` | The control plane writes pixelmap tiles into the installation's pixelmap store on the slide claim instead of uploading them. The EMPAIA SDK reads these two variables. The control-plane pod then runs as UID 1000 without an `fsGroup`, and mounts the claim read-write. |
| `empaia.pixelmapDirectWrite.subPath` | `""`, required when enabled | mount | The pixelmap store's directory inside the slide claim. |
| `empaia.dnsSearches` | `[]` | pod `dnsConfig.searches` | Extra DNS search domains, for installations that hand out short App Service host names from another namespace. |
| `empaia.marketplace.url` | `""` | `EMPAIA_MARKETPLACE_URL` | The marketplace to register apps in. Empty: no registration. |
| `empaia.marketplace.organizationId` | `""`, required with a URL | `EMPAIA_ORGANIZATION_ID` | The organization that owns the apps. |
| `empaia.marketplace.jesTarget` | `model-service` | `EMPAIA_JES_TARGET` | This deployment's name among the Job Execution Service's HTTP targets. It is part of each app's image reference and marks the apps and triggers this deployment owns, so it must be unique per installation. |
| `empaia.marketplace.mdsUrl` | `""` | `EMPAIA_MDS_URL` | The installation's Medical Data Service, where preprocessing triggers are kept. Empty leaves triggers alone. |
| `empaia.marketplace.idpUrl` | `""` | `EMPAIA_IDP_URL` | Identity provider for client credentials. Empty sends requests without `Authorization`. |
| `empaia.marketplace.clientId` | `""`, required with `idpUrl` | `EMPAIA_CLIENT_ID` | |
| `empaia.marketplace.existingSecret` | `""`, required with `idpUrl` | `EMPAIA_CLIENT_SECRET` | Name of an existing Secret holding the client secret. |
| `empaia.marketplace.clientSecretKey` | `client-secret` | | The key in that Secret. |

`EmpaiaSettings` (`src/model_service/providers/empaia/settings.py`) reads the
variables with the prefix `EMPAIA_`. One has no chart value:

| Variable | Code default | Meaning |
| --- | --- | --- |
| `EMPAIA_APP_SERVICE_TIMEOUT_SECONDS` | 60 | Timeout of each App Service, marketplace and Medical Data Service call. |

The control plane gets all of them. Worker files include the helper
`model-service.empaiaEnv`, which gives the pipeline runner `EMPAIA_API_URLS`,
`EMPAIA_WORKSPACE_ROOT` and `EMPAIA_SLIDE_ROOT`, and the helpers
`model-service.slideVolumeMount`, `model-service.slideVolume` and
`model-service.empaiaDns` for the slide volume and DNS. A worker file must
mount the workspace claim itself.

Settings that go together are checked at start: a marketplace URL needs an
organization ID, a Medical Data Service URL needs a marketplace, and an
identity provider URL needs the client ID and secret.

How the provider uses these is in
[EMPAIA Integration](../architecture/empaia.md).

## From a model file to a Serve application

The chart renders one Serve application per deployed model, from its
catalog file after the environment's patch.

| Serve option | Comes from |
| --- | --- |
| application `name`, `route_prefix` | the file name: `<id>`, `/<id>` |
| `import_path` | `model_service.model_host.serve:app`, the same for every model |
| deployment `name` | `Model` |
| `ray_actor_options.num_cpus` | `resources.cpus`, 1 when left out |
| `ray_actor_options.num_gpus` | `resources.gpus`, 0 when left out |
| `ray_actor_options.memory` | `resources.memory_gib` in bytes, required |
| `ray_actor_options.resources` | the CPU marker resource, only for a model without a GPU |
| `ray_actor_options.runtime_env.env_vars` | `modelSettings.env` |
| `autoscaling_config.min_replicas` | `serving.min_replicas`, else 0 |
| `autoscaling_config.max_replicas` | `serving.max_replicas`, else 4 |
| `autoscaling_config.target_ongoing_requests` | `serving.target_ongoing_requests`, else half of `batching.max_size`, at least 1 |
| `autoscaling_config.downscale_delay_s` | `serving.downscale_delay_s`, only when given; otherwise Ray's default |
| `max_ongoing_requests` | `serving.max_ongoing_requests`, else 2 × `batching.max_size` |
| `max_queued_requests` | `serving.max_queued_requests`, else 16 × `batching.max_size` |
| `runtime_env.config.setup_timeout_seconds` | `modelSettings.setupTimeoutSeconds`, when set |
| `user_config` | `{id, declaration, cache_root}`: the ID, the model document after the patch, and `modelSettings.cacheRoot` |

`batching.max_size` and `batching.wait_s` do not become Serve options: the
model host batches tiles itself
([Queues and Backpressure](../architecture/queues-and-backpressure.md#batching-in-the-model-host)).
Keep `max_ongoing_requests` at or above `batching.max_size`, or batches never
fill.

`serving.max_concurrent_runs` is not a Serve option either. The control
plane reads it as the number of scheduled runs that may use the model at
once.

The contract is written out in `src/model_service/model_host/__init__.py`
and rendered by `model-service.modelApplication` in
`deploy/helm/templates/_helpers.tpl`.

## Environment patches

A patch has the path of its base file under the environment folder:
`deploy/helm/environments/<environment>/models/<id>.yaml` patches
`catalog/models/<id>.yaml`. A patch without a base file fails the render and
the catalog load.

The merge is the same in the chart and in the catalog loader
(`src/model_service/catalog/merge.py`):

- mappings merge key by key;
- a scalar or a list replaces the base value;
- `null` removes the key.

A patch is checked by `catalog/.schemas/models.patch.schema.json` or
`pipelines.patch.schema.json`, where every key is optional. Start the file
with the schema comment to get editor completion:

```yaml
# yaml-language-server: $schema=../../../../../catalog/.schemas/models.patch.schema.json
batching: {max_size: 64}
resources: {gpus: 0.5, cpus: 2}
serving: {max_replicas: 1, downscale_delay_s: 300}
```

`uv run pytest tests/catalog` loads the catalog once per environment folder,
so it checks every patch. [Adding a model](adding-models.md#per-environment-differences)
shows the pitfalls, such as a patch of `loader.uri` that keeps the base
file's `sha256`.

## Worker groups

A worker file is one `workerGroupSpecs` entry of the RayService, rendered as
a Helm template. Nothing in it is read by model-service code; it is plain
KubeRay configuration. The parts that interact with the settings above:

| In the worker file | Interacts with |
| --- | --- |
| `rayStartParams.resources` on CPU groups, from the helper `model-service.cpuWorkerRayResources` | `cpuWorkerResource`: without it the runner and CPU-only models cannot be placed. |
| `rayStartParams.num-cpus`, `num-gpus`, and the pod's resource limits | Each model's `resources` and the runner's `ray_actor_options`. A replica is placed only on a worker with that much free. |
| `minReplicas`, `maxReplicas` | How many workers the Ray autoscaler may start. With `minReplicas: 0` the group scales to zero when idle. |
| `TMPDIR` and its `emptyDir`, from the `model-service.tmpDir*` helpers | `tmpDir.size`. |
| Volume mounts | `sharedStorageRoots`, `modelSettings.cacheRoot`, `HF_HOME`, `empaia.workspaceRoot`, `empaia.slideVolume`. |
| `env` | Loader credentials, proxy variables, the Ray log settings from `model-service.rayLogEnv`, the EMPAIA variables. |

## Fixed in the templates

These have no value. Changing one means editing the template.

| Setting | Where | Value |
| --- | --- | --- |
| Ray version | `templates/rayservice.yaml` | 2.58.0 |
| Ray autoscaler idle timeout | `templates/rayservice.yaml` | 60 s before an idle worker pod is removed |
| Ray head | `templates/rayservice.yaml` | 0 CPUs for Ray tasks, 4 GiB memory, a fixed `HTTPS_PROXY`. Edit the proxy for a cluster with another one or none. |
| Serve logging | `templates/rayservice.yaml` | JSON, no access log |
| Control-plane probes | `templates/control-plane-deployment.yaml` | readiness `/readyz`, liveness `/healthz` |
| Control-plane rollout | `templates/control-plane-deployment.yaml` | rolling, one extra pod, none unavailable |
| Database name and user | `templates/postgres.yaml` | `model_service` |

## Related

- [Deployment Guide](deployment-guide.md)
- [Troubleshooting](troubleshooting.md)
- [Queues and Backpressure](../architecture/queues-and-backpressure.md)
- [Adding a model](adding-models.md): `batching`, `resources` and `serving`
  in a model file.
