# Troubleshooting

This page lists the most common issues when deploying and running Model Service. The commands under [Helpful Commands](#helpful-commands) assume a release named `model-service` in `<namespace>`.

## Quick Triage Checklist

Ask the control plane first:

| Route | Healthy | Unhealthy |
| --- | --- | --- |
| `GET /healthz` | 200 `{"status":"ok"}` | 503 `worker stopped` or `catalog watcher stopped`. Kubernetes restarts the pod. |
| `GET /readyz` | 200 `{"status":"ok"}` | 503 `scheduling_unavailable`: PostgreSQL does not answer. |
| `GET /healthz/catalog` | 200 `{"status":"loaded","error":null}` | 503 `{"status":"reload_failed","error":"…"}`: the deployed catalog does not load and the previous one is still serving. |
| `GET /healthz/deployments` | 200 `{"status":"ready","missing_routes":[]}` | 503 `unreachable`: Ray Serve does not answer. 503 `missing_applications`: Serve lacks the route of a model or of the runner (`/pipelines`). |

A present route means the application is deployed, not that a replica is running. Then look at what one model runs (`GET /<model-id>/describe` on Ray Serve), at the RayService's per-application status and at the pods. A failed execution says why itself in `error.code` and `error.message`.

The control plane and the pipeline runner log JSON lines that name the `execution_id` and, on the control plane, the `request_id` (your `X-Request-ID`). The runner and the model replicas log to the stdout of their worker pod. The Ray dashboard is on port 8265 of the head.

## A Catalog File Does Not Load

### Symptoms

- `uv run pytest tests/catalog` fails.
- After a deploy, `GET /healthz/catalog` answers 503 with `reload_failed`.
- A control plane that starts with an invalid catalog exits, and its pod restarts in a loop.

### Causes

A model or pipeline file, or an environment patch, is invalid. One load lists every error:

```text
<file>:<yaml path>: <what's wrong>. <what would fit>. Hint: <how to fix>
```

### Fix

Correct the file the error names, run `uv run pytest tests/catalog`, then `helm upgrade` again. Until then a running control plane keeps serving the previous catalog.

If `/healthz/catalog` says `loaded` but `GET /v1/models` still shows the old state, wait a minute or so: each control-plane pod reloads on its own and logs `model catalog reloaded: …`.

## The Chart Does Not Render

### Symptoms

- `helm upgrade` or `helm template` stops with a message that names the value to set.

### Causes

Most messages say what to do. The ones that need a hint:

- `environment is required` or `secrets.huggingface.token is required`: pass the environment's `values.yaml` and `secrets.yaml` with `-f`.
- `secrets.database.password differs from the one in Secret <release>-db`: remove it from `secrets.yaml`. The same applies to `providerContextKey`.
- `model <id> needs batching.max_size` or `resources.memory_gib`: `uv run pytest tests/catalog` reports it with more detail.
- `empaia.… is required with …`: complete the `empaia` block, or empty `empaia.apiUrls` to turn EMPAIA off.

### Fix

Set the value the message names. Never apply `helm template` output: it holds freshly generated database credentials. Preview with `--dry-run=server`.

## A Model Stays Cold

### Symptoms

- A synchronous run keeps answering 429 `pipeline_runner_backpressure`, or a scheduled execution stays `queued` while the control plane logs `execution requeued: …`.
- The RayService status keeps the model's deployment in `UPSCALING`.

### Causes

With `min_replicas: 0`, a first request has to start a worker pod, download the weights and, for a TensorRT model, build the engine. Meanwhile the job is requeued without spending an attempt ([Queues and Backpressure](../architecture/queues-and-backpressure.md#backpressure-flow)). That is normal and ends on its own, unless the replica can never be placed. The execution then fails with `execution_deadline_exceeded`. Reasons:

- No worker group offers the model's `resources` on one worker.
- The group is at `maxReplicas`, or the cluster has no free GPU, so the worker pod stays `Pending`.
- Another replica holds the worker's CPUs. CPU-only models and the pipeline runner share the CPU workers.
- A CPU worker group does not advertise the CPU marker resource (`cpuWorkerResource`).

### Fix

Read the message in the RayService status and the worker pod's events. Then change the model's `resources` in its file or patch, or the worker file. Do not raise `maximumBackoffSeconds` to give it time.

## `missing_applications` After a Deploy

### Symptoms

- `GET /healthz/deployments` answers 503 with `missing_routes` such as `["/my-model"]`.

### Causes

Right after an upgrade this passes. If it lasts, the application failed to deploy, almost always from an import error in a new image or an invalid model document.

### Fix

Read the application's `DEPLOY_FAILED` message in the RayService status and the Serve controller's log on the head pod.

## A Replica Fails at Start

### Symptoms

- The RayService status shows a model's deployment as failed or restarting, and the replica's log shows why.

### Causes

| Log shows | Cause | Fix |
| --- | --- | --- |
| A download error from `mlflow.artifacts.download_artifacts` | `MLFLOW_TRACKING_URI` is unset or unreachable from the worker, or the server wants credentials. | Set `modelSettings.env.MLFLOW_TRACKING_URI`. Give the worker `MLFLOW_TRACKING_USERNAME` and `MLFLOW_TRACKING_PASSWORD` in its worker file. |
| `<uri> has sha256 <hex>, but the model pins <hex>` | The MLflow artifact is not the file `loader.sha256` pins. | Pin the new checksum, or point the URI at the original artifact. In a patch, `sha256: null` removes the pin. |
| An authorization error from the Hugging Face Hub | The repository is gated and the worker has no valid `HF_TOKEN`. | Set `secrets.huggingface.token` and reference the Secret in the worker file. The account must have accepted the model's terms. |
| `No space left on device` under the cache root or `HF_HOME` | A cache claim is full. | Delete unused folders ([Deployment Guide](deployment-guide.md#the-caches-only-grow)), or enlarge the claim. |
| The `runtime_env` setup times out | | Raise `modelSettings.setupTimeoutSeconds`. |

A TensorRT build that takes many minutes is not an error: the first start after a digest change builds the engine again.

### Fix

Apply the matching row. Afterwards check `GET /<model-id>/describe`: a GPU model that lists only `CPUExecutionProvider` runs on a worker without the GPU image or without a GPU.

## `model_contract_mismatch`

### Symptoms

A run fails with this code and one of these messages:

- `model '<id>' is running a declaration that differs from the one the pipeline was admitted with`
- `model '<id>' is running other weights than its file pins`

### Causes

The first means the control plane and Ray Serve hold different versions of the model file. During a rollout that passes. It lasts for an execution admitted before a change of the model's digest. The second means the replica loaded another weights revision than the file pins.

### Fix

For a rollout, wait until `GET /<model-id>/describe` reports the digest that `GET /v1/models/<model-id>` shows. Cancel and resubmit executions admitted before the change, and next time drain the queue first ([Deployment Guide](deployment-guide.md#releases-that-break-executions-in-flight)).

## `invalid_model_output`

### Symptoms

- A run fails with `model '<id>' returned an invalid output`, HTTP 502 on a synchronous run. It is not retried.

### Causes

A tile's output broke the model's `output:` declaration. The model replica's log says how, as `<id> returned <what>. Hint: <fix>`: a wrong shape or dtype, a value that is not finite, a missing batch axis, or a value outside the declared range. The last usually means the graph returns logits where probabilities are declared: add `sigmoid` or `softmax` to `post:`, or fix `output.range`.

### Fix

Correct the model file as the hint says ([Adding a Model](adding-models.md#input-and-output-rules)).

## A Run or Execution Failed

### Symptoms

- A synchronous run answers an [error envelope](http-api.md#errors) with one of the codes below, or a failed execution carries one in `error.code`.

### Causes

Run failures come from the pipeline runner:

| Code | Status on `/run` | Retried | Meaning and what to do |
| --- | --- | --- | --- |
| `model_failed` | 503 | yes | A model call failed three times in a row. Read the model replica's log: usually an out-of-memory kill or a crashed replica. |
| `model_contract_mismatch` | 503 | yes | [Above](#model_contract_mismatch). |
| `invalid_model_output` | 502 | no | [Above](#invalid_model_output). |
| `input_unavailable` | 503 or 500 | depends | The provider could not supply an input. EMPAIA jobs only. |
| `run_deadline_exceeded` | 504 | no | Give the run a later `deadline_at` or `requested_timeout_seconds`, or more model replicas. |
| `run_internal_error` | 500 | no | An exception in a component or the runner. The runner's log has the traceback under the same `execution_id`. |

The scheduler adds its own codes to failed executions:

- `execution_deadline_exceeded`: Most often a model that never became ready, see [A Model Stays Cold](#a-model-stays-cold).
- `processing_attempts_exhausted`, `provider_finish_attempts_exhausted`: Attempts or deliveries were abandoned too often because their control-plane pod died or lost its lease. Look for control-plane restarts and database outages.
- `run_outcome_unknown`: The connection to the runner broke after the run was sent, typically when a worker pod is replaced. Retried.
- `invalid_run_request`: The runner refused the stored request: an input file is gone, or the root is not mounted or not allowed on the worker.
- `output_unavailable`: The control plane could not move the output to `output_path`. Check that it mounts the shared volume read-write at the same path as the workers.
- `provider_finish_outcome_unknown`: A delivery was interrupted after it may have written something. Check the destination by hand.
- `protected_context_unreadable`: `PROVIDER_CONTEXT_KEY` is not the key the provider credentials were stored with. Restore the Secret `<release>-db`.
- `stored_execution_undecodable`: The execution was written by a version this one cannot read. Drain the queue before such a release.

### Fix

Follow the entry of the code.

## A Run Request Is Refused

### Symptoms

- `POST /v1/pipelines/{id}/run` or `/schedule` answers 422, 429 or 503.

### Causes

| Answer | Meaning | What to do |
| --- | --- | --- |
| 422 `shared-storage root is not allowed on this server`, `is unavailable` or `must be a directory` | The root is not within `sharedStorageRoots`, or not mounted in the pod that checked it. | List the root, and mount the shared volume at the same path in the control plane and in every worker. |
| 429 `pipeline_runner_backpressure` | The runner or a model had no replica or no capacity. Nothing ran. | Retry after `Retry-After`, or use `/schedule`, which waits. If it never ends, see [A Model Stays Cold](#a-model-stays-cold). To take more runs at once, raise the runner's `max_ongoing_requests`, `max_queued_requests` or `max_replicas`. |
| 503 `pipeline_runner_unavailable` | The connection to the runner broke. The run may have happened. | Check for the output file, then retry. |
| 503 `scheduling_unavailable` | PostgreSQL does not answer. | Check the `<release>-postgres` pod and its claim. |

### Fix

Apply the matching row. Other 422 messages name the caller's mistake, and another 503 with `retryable: true` is a run failure [above](#a-run-or-execution-failed).

## Pods Pending, Evicted or Killed

### Symptoms

- A pod stays `Pending`, is `Evicted`, or its container is `OOMKilled`.
- Runs fail with `run_outcome_unknown` or `model_failed` in bursts.

### Causes

| Symptom | Cause | Fix |
| --- | --- | --- |
| A worker pod stays `Pending` | No node with the CPU, memory or GPU the pod requests, or a namespace quota. During a Ray image or worker change two Ray clusters count against it. | `kubectl describe pod` names the reason. Lower the worker's requests or free capacity. |
| A worker pod is `Evicted` over `ephemeral-storage` or an `emptyDir` limit | Stitched maps outgrew `tmpDir.size` or the pod's `ephemeral-storage` limit. | Raise both, or lower the runs one worker executes at once ([Deployment Guide](deployment-guide.md#local-disk-for-stitched-maps)). |
| A worker container is `OOMKilled` | Ray reserves `resources.memory_gib` and the runner's `memory` but does not enforce them. | Raise the pod's memory limit above the sum of the replicas Ray may place on it plus Ray's overhead, or raise `memory_gib` so Ray places fewer. |
| The control plane is `OOMKilled` or slow to publish | Its limit is 512 MiB by default, and with EMPAIA it builds the pixelmap from each score grid. | Raise `controlPlane.resources`. |
| Runs fail in bursts | Worker pods are replaced under running work. | Find the pod event that matches the time. |
| The Ray head or a worker crashes at start and its log says a thread could not be created | Ray sizes its thread pools to the node's CPUs, not the pod's, and a large node can exceed the cluster's process limit per pod. | The chart caps the pools (`rayThreadEnv` in `templates/_helpers.tpl`). Lower the values there if your nodes are larger. |

### Fix

Apply the matching row.

## EMPAIA Jobs

Background is in [EMPAIA Integration](../architecture/empaia.md).

### Symptoms

- The app does not appear in the installation, or does not change after a catalog change.
- The Job Execution Service gets a 422 or 503 when it submits a job, or a job fails with a message that names EMPAIA.

### Causes

| Symptom | Cause | Fix |
| --- | --- | --- |
| The app does not appear | Registration is off (`empaia.marketplace.url` empty), or the control plane logs `EMPAIA app registration failed N time(s), retrying in 60 s: …`. | From the third failure on it is a setting: check the marketplace URL, the organization ID and the client credentials. |
| The log says `EMPAIA apps of the reloaded catalog are invalid, the previous ones stay: …` | A pipeline's generated EAD or viewer configuration fails its schema. | Fix the pipeline's `providers.empaia`, usually its `viewer` block. |
| 422 `EMPAIA api_url is not an allowed AppService` | The job's App Service URL is not in `empaia.apiUrls`. | List the URL exactly as the installation hands it to jobs. |
| 422 `pipeline '<id>' is not offered in EMPAIA` | An earlier app points at a pipeline that is not deployed or has no `providers.empaia`. | Deploy the pipeline, or let registration retire the app. |
| 503 `EMPAIA AppService is temporarily unavailable` | The control plane cannot reach the App Service. | Check the URL resolves from the control-plane pod. Short host names need `empaia.dnsSearches`. |
| `EMPAIA slide is not on the slide volume model-service reads`, or `EMPAIA input is unavailable on shared storage` | The slide's path is outside `EMPAIA_SLIDE_ROOT` or missing in the pod. | Mount the slide claim with `empaia.slideVolume` at the slide service's path, in the control plane and every worker file. |
| `empaia_finish_failed` | Publishing the result failed, for example `EMPAIA rejected the job credential`. | Read the control plane's log for that `execution_id`. The publication is not repeated, so a partly written pixelmap can remain in EMPAIA. |

### Fix

Apply the matching row.

## Generated Files Are Stale

### Symptoms

- `uv run pytest tests/test_generated.py` fails.

### Fix

A component, a value type or a catalog file changed. Run the generator ([Helpful Commands](#helpful-commands)) and commit what it writes.

## Helpful Commands

```bash
# reach the control plane
kubectl -n <namespace> port-forward svc/model-service-control-plane 8080:8080
curl localhost:8080/healthz/catalog
curl localhost:8080/healthz/deployments
curl localhost:8080/v1/executions/<execution-id>

# reach Ray Serve
kubectl -n <namespace> port-forward svc/model-service-serve-svc 8000:8000
curl localhost:8000/<model-id>/describe   # digest, weights_revision, execution_providers

# application status, pods and their events
kubectl -n <namespace> get rayservice model-service -o yaml
kubectl -n <namespace> get pods
kubectl -n <namespace> describe pod <pod>

# control-plane log (picks one of the pods)
kubectl -n <namespace> logs deployment/model-service-control-plane

# check the catalog, regenerate schemas and docs/reference/
uv run pytest tests/catalog
PYTHONPATH=src uv run tools/generate.py
```

## Related Guides

- [Deployment Guide](deployment-guide.md)
- [Configuration Reference](configuration-reference.md)
- [HTTP API](http-api.md)
- [Queues and Backpressure](../architecture/queues-and-backpressure.md)
