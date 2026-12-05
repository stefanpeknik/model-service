# Troubleshooting

This page lists the most common issues when deploying and running Model Service. Error codes, statuses and log lines are quoted as the code writes them. The commands are collected under [Helpful Commands](#helpful-commands); they assume a release named `model-service` in `<namespace>`.

## Quick Triage Checklist

Start here before digging deeper. Ask the control plane first: its four health routes separate most problems.

| Route | Healthy | Unhealthy |
| --- | --- | --- |
| `GET /healthz` | 200 `{"status":"ok"}` | 503 `worker stopped` or `catalog watcher stopped`: the process can no longer run executions or pick up catalog changes. Kubernetes restarts the pod (liveness probe). |
| `GET /readyz` | 200 `{"status":"ok"}` | 503 `scheduling_unavailable`, in the error envelope: PostgreSQL does not answer. The pod is taken out of the Service (readiness probe). |
| `GET /healthz/catalog` | 200 `{"status":"loaded","error":null}` | 503 `{"status":"reload_failed","error":"…"}`: the deployed catalog does not load and the previous one is still serving. |
| `GET /healthz/deployments` | 200 `{"status":"ready","missing_routes":[]}` | 503 `unreachable`: Ray Serve does not answer. 503 `missing_applications` with `missing_routes`: Serve runs, but lacks the route of a model or of the runner (`/pipelines`). |

`/healthz/deployments` compares the catalog with the routes Ray Serve exposes. A present route means the application is deployed, not that a replica is running, since models may scale to zero. It answers per request and is not a probe, so a broken Ray cluster never restarts the control plane.

Then look at what one model runs (`GET /<model-id>/describe` on Ray Serve), at the RayService's per-application status and at the pods.

An execution that failed says why itself: `GET /v1/executions/{id}` returns `error.code` and `error.message`.

The logs:

- **Control plane**: JSON lines with `time`, `level`, `logger`, `message`, the HTTP request's `request_id` and, for scheduler work, the `execution_id`. A caller may send its own `X-Request-ID`; the response returns it.
- **Pipeline runner**: JSON lines on the stdout of the CPU worker pod it runs on, each naming its `execution_id`. A run logs its stages and timings.
- **Model replicas**: the stdout of the worker pod the replica runs on, and the Serve page of the Ray dashboard (port 8265 on the head).

## A Catalog File Does Not Load

### Symptoms

- `uv run pytest tests/catalog` fails.
- After a deploy, `GET /healthz/catalog` answers 503 with `reload_failed`.
- The control plane's log says `model catalog not reloaded, the previous one stays: …`.
- A control plane that starts with an invalid catalog exits at start and its pod restarts in a loop. The traceback in its log ends with the same error list.

### Causes

A model or pipeline file, or an environment patch, is invalid. Every error has one format, and one load lists all of them:

```text
<file>:<yaml path>: <what's wrong>. <what would fit>. Hint: <how to fix>
```

When a patch set the offending key, the error names the patch file.

### Fix

Correct the file the error names and run `uv run pytest tests/catalog`, which loads the catalog for every environment folder. Then `helm upgrade` again.

Until a valid catalog arrives, a running control plane keeps serving the previous one, so nothing is down, but the change is not live either. A control plane that starts with an invalid catalog has no previous one to keep; a rolling update leaves the old pods running in that case.

## The Change Is Deployed but Not Visible

### Symptoms

- `helm upgrade` succeeded, `GET /v1/models` or `/v1/pipelines` still shows the old state, and `/healthz/catalog` says `loaded`.

### Causes

Kubernetes has not yet updated the mounted ConfigMap, which typically takes up to a minute or so. The control plane then needs up to `CATALOG_RELOAD_SECONDS` (10) more. Each control-plane pod reloads on its own, so for a moment two pods can answer differently.

### Fix

Wait. A successful reload logs `model catalog reloaded: <models>; pipelines: <pipelines>`. If `/healthz/deployments` then reports `missing_applications`, the catalog is ahead of Ray Serve: see [`missing_applications` After a Deploy](#missing_applications-after-a-deploy).

## The Chart Does Not Render

### Symptoms

- `helm upgrade` or `helm template` stops with a message that names the value to set.

### Causes

A required value is missing, or two values contradict each other.

### Fix

- `environment is required: the folder in environments/ this release deploys`: Pass the environment's `values.yaml` with `-f`; it sets `environment`.
- `rayImage.tag is required`, `rayGpuImage.tag is required`, `controlPlane.image.tag is required`: Set the image tags in the environment's values.
- `storage.storageClassName is required`: Set the storage class.
- `controlPlane.sharedStorage.existingClaim is required`: Name the claim with the shared volume.
- `secrets.huggingface.token is required (environments/<env>/secrets.yaml)`: Pass the environment's `secrets.yaml` as a second `-f`.
- `secrets.mlflow.token is required with a username`: Give both or neither.
- `secrets.database.password differs from the one in Secret <release>-db; the database still uses the old one. Remove it from secrets.yaml.`: Remove it. The stored value is kept. The same applies to `providerContextKey`.
- `secrets.database.password must be letters and digits only`: It goes into the database URL unescaped.
- `models names <id>, but catalog/models/<id>.yaml does not exist` (also for `pipelines`): Fix the ID in the values.
- `pipeline <id> calls model <model>, which this release does not deploy: add it to models or leave <id> out of pipelines`: Deploy the model too, or drop the pipeline.
- `<path> patches a file catalog/models/ does not have`: Rename or delete the patch; a patch has its base file's name.
- `workers names <name>, but environments/<env>/workers/<name>.yaml does not exist`: Fix `workers` or add the file.
- `model <id> needs batching.max_size`, `model <id> needs resources.memory_gib`: The model file lacks a required key. `uv run pytest tests/catalog` reports it with more detail.
- `empaia.workspaceClaim is required with apiUrls`, `empaia.slideVolume.mountPath is required with a claim`, `empaia.marketplace.organizationId is required with a marketplace url`, and similar: Complete the `empaia` block, or empty `empaia.apiUrls` to turn EMPAIA off.

`helm template` output shows freshly generated database credentials. That is expected and is the reason never to apply it; preview with `--dry-run=server`.

## A Model Stays Cold

### Symptoms

- A synchronous run answers 429 `pipeline_runner_backpressure`.
- A scheduled execution stays `queued` and the control plane logs `execution requeued: …` again and again, for example `pipeline runner not ready: HTTP 503` or the runner's `model '<id>' has no replica ready yet`.
- The runner logs `model <id> has no replica ready; requeueing`.
- The RayService status keeps the model's deployment in Ray's `UPSCALING` state, with Ray's message about what it is waiting for.

### Causes

With `min_replicas: 0`, a first request has to start a worker pod, download the weights and, for a TensorRT model, build the engine. That takes longer than the runner waits for a model, so the job goes back to the queue without spending an attempt and returns after a backoff ([Queues and Backpressure](../architecture/queues-and-backpressure.md#backpressure-flow)). This is normal on a cold cluster and ends on its own.

It does not end when the replica can never be placed. The execution then requeues until its deadline and fails with `execution_deadline_exceeded`. Reasons:

- No worker group has what the replica reserves. A model asks Ray for `resources.cpus`, `resources.gpus` and `resources.memory_gib`; the group's `rayStartParams` and pod limits must offer at least that on one worker.
- The group is at `maxReplicas`, or the cluster has no free GPU, so the worker pod stays `Pending`. `kubectl describe pod` shows the scheduling event.
- Another replica holds the worker's CPUs. A model without a GPU and the pipeline runner share the CPU workers.
- A CPU worker group does not advertise the CPU marker resource (`cpuWorkerResource`), so nothing CPU-only can be placed anywhere.

### Fix

Read the message in the RayService status and the worker pod's events. Then change the model's `resources` in its file or patch, or the worker file. Do not raise `maximumBackoffSeconds` to "give it time": keep it at most half of the deployments' `downscale_delay_s`, or a replica that came up is gone again before the job returns.

## `missing_applications` After a Deploy

### Symptoms

- `GET /healthz/deployments` answers 503 with `missing_routes` such as `["/my-model"]`.

### Causes

The control plane's catalog lists a model, or the runner, that Ray Serve does not expose. Right after an upgrade Serve may simply not have applied the new configuration yet. If it lasts, the application failed to deploy: the RayService status shows it in Ray's `DEPLOY_FAILED` state with the error.

### Fix

A failed application is almost always an import error in a new image or an invalid model document. Read the application's message in the RayService status and the Serve controller's log on the head pod.

## A Replica Fails at Start

### Symptoms

- The RayService status shows a model's deployment as failed or restarting.
- The replica's log shows the failure. A model replica fetches its weights and loads the runtime when it starts.

### Causes

| Log shows | Cause | Fix |
| --- | --- | --- |
| A download error from `mlflow.artifacts.download_artifacts` | `MLFLOW_TRACKING_URI` is unset or unreachable from the worker, the worker has no proxy settings, or the server wants credentials. | Set `modelSettings.env.MLFLOW_TRACKING_URI` for the environment. Give the worker `MLFLOW_TRACKING_USERNAME` and `MLFLOW_TRACKING_PASSWORD` from the Secret `<release>-mlflow` in its worker file. |
| `<uri> has sha256 <hex>, but the model pins <hex>` | The MLflow artifact under that URI is not the file the model's `loader.sha256` pins. It was overwritten, or a patch changed `loader.uri` and kept the base file's `sha256`. | Pin the new file's checksum, or point the URI at the original artifact. In a patch, `sha256: null` removes the pin. |
| An authorization error from the Hugging Face Hub | The repository is gated and the worker has no valid `HF_TOKEN`. | Put the token in `secrets.huggingface.token` and reference the Secret `<release>-huggingface` in the worker file. The account must have accepted the model's terms. |
| `No space left on device` under the cache root or `HF_HOME` | A cache claim is full. Nothing prunes the caches. | Delete the folders of digests no deployed model has ([Deployment Guide](deployment-guide.md#the-caches-only-grow)), or enlarge the claim. |
| The application's `runtime_env` setup times out | Setup took longer than `modelSettings.setupTimeoutSeconds`. | Raise it. |
| A TensorRT build that takes many minutes | Not an error. The first start after a digest change builds the engine again. | Wait. Later starts read the engine from the cache. |

### Fix

Apply the fix in the row that matches the log. Afterwards `GET /<model-id>/describe` shows which execution providers the replica really uses. A GPU model that lists only `CPUExecutionProvider` is running on a worker without the GPU image or without a GPU.

## `model_contract_mismatch`

### Symptoms

A run fails with this code and one of these messages:

- `model '<id>' is running a declaration that differs from the one the pipeline was admitted with`
- `model '<id>' is running other weights than its file pins`
- `model '<id>' does not report what it runs`

### Causes

The runner compares what the running replica reports with what the run was admitted with.

- The first message means the digests differ: the control plane and Ray Serve hold different versions of the model file. That is expected for a short time during a rollout, and the failure is retryable, so a scheduled execution tries again. It lasts when an execution was admitted before a change of the model's digest: its stored document keeps the old digest and every attempt fails the same way.
- The second message means the replica loaded weights whose revision is not the one the file pins (a Hugging Face commit, an MLflow `sha256`).

### Fix

For a rollout, wait until `GET /<model-id>/describe` reports the digest that `GET /v1/models/<model-id>` shows. For executions admitted before the change, cancel and resubmit them. To avoid it, drain the queue before a release that changes a digest ([Deployment Guide](deployment-guide.md#releases-that-break-executions-in-flight)).

## `invalid_model_output`

### Symptoms

- A run fails with `model '<id>' returned an invalid output`, HTTP 502 on a synchronous run. It is not retried.

### Causes

A tile's output broke the model's `output:` declaration. The model replica's log has the detail, in the form `<id> returned <what>. Hint: <fix>`:

- another shape than declared: `output.shape` or a `post:` transform is wrong.
- a dtype other than float32: Cast in the runtime or a `post:` transform.
- `a value that is not finite`: NaN or infinity. Check the weights and the input normalisation.
- `<value>, outside the declared range [<low>, <high>]`: The graph returns logits where probabilities are declared. Add `sigmoid` or `softmax` to `post:`, or fix `output.range`.
- `<shape> for a batch of <n> tiles; the first axis must be the batch`: The runtime's output has no batch axis.

### Fix

Correct the model file as the hint says ([Adding a Model](adding-models.md#input-and-output-rules)).

## A Run or Execution Failed

### Symptoms

- A synchronous run answers an error envelope ([HTTP API](http-api.md#errors)) with one of the codes below.
- A failed execution carries one in `error.code`.

### Causes

Run failures come from the pipeline runner. A synchronous run answers 503 when the failure is retryable, otherwise the status shown.

| Code | Status on `/run` | Retried | Meaning and what to do |
| --- | --- | --- | --- |
| `model_failed` | 503 | yes | A model call failed three times in a row, or the model could not be reached. Read the model replica's log: an out-of-memory kill and a crashed replica are the usual causes. |
| `model_contract_mismatch` | 503 | yes | [Above](#model_contract_mismatch). |
| `invalid_model_output` | 502 | no | [Above](#invalid_model_output). |
| `input_unavailable` | 503 or 500 | depends | The provider could not supply an input. The message says which and why. Raised for EMPAIA jobs only. |
| `run_deadline_exceeded` | 504 | no | The run did not finish before its deadline (`pipeline deadline was exceeded`). Give it a later `deadline_at` or `requested_timeout_seconds`, or more model replicas. |
| `run_internal_error` | 500 | no | `pipeline '<id>' failed unexpectedly`: an exception in a component or the runner. The runner's log has the traceback under the same `execution_id`. |

A retried failure uses one of the execution's `PROCESSING_ATTEMPTS`. When they run out, the execution fails with the last attempt's code.

The scheduler adds its own codes to failed executions:

- `execution_deadline_exceeded`: The execution's deadline passed while it was queued, requeued or running. Most often a model that never became ready: see [A Model Stays Cold](#a-model-stays-cold).
- `processing_attempts_exhausted`: Attempts were abandoned (their control-plane pod died or lost its lease) as many times as `PROCESSING_ATTEMPTS` allows. Look for control-plane restarts and database outages.
- `run_outcome_unknown`: The connection to the runner broke after the run was sent, or the runner answered something unreadable. Typical when a worker pod is replaced or evicted in the middle of a run. It is retried.
- `invalid_run_request`: The runner refused the stored request: an input file is gone, the root is not mounted or not allowed on the worker, or the stored document does not load with the runner's code. The message says which. Not retried.
- `output_unavailable`: The run finished, but the control plane could not move its file to `output_path` in any of the `PROVIDER_FINISH_ATTEMPTS` tries. Check that the control plane mounts the shared volume read-write at the same path as the workers.
- `provider_finish_attempts_exhausted`: Deliveries of the result were abandoned (their control-plane pod died or lost its lease) as many times as `PROVIDER_FINISH_ATTEMPTS` allows.
- `provider_finish_outcome_unknown`: A delivery was interrupted after it may have written something. It is not retried, because a second write could duplicate the first. Check the destination by hand. Does not occur for runs of the `/v1` API.
- `protected_context_unreadable`: The stored provider credentials cannot be decrypted: `PROVIDER_CONTEXT_KEY` is not the key they were stored with. Restore the Secret `<release>-db`; do not generate a new key over a database with executions in flight.
- `stored_execution_undecodable`: The execution was written by a version whose stored format this version cannot read. Drain the queue before such a release.

### Fix

Follow the entry of the code. For a code that is retried, a scheduled execution recovers on its own unless the cause lasts.

## 422 on a Run Request

### Symptoms

- `POST /v1/pipelines/{id}/run` or `/schedule` answers 422 `invalid_request`. The message names the problem.

### Causes

The messages that are configuration rather than a caller's typo:

- `shared-storage root is not allowed on this server`: The request's `input_access.state.root` is not within a directory listed in `sharedStorageRoots`.
- `shared-storage root is unavailable`, `shared-storage root must be a directory`: The root is not mounted in the pod that checked it.
- `shared-storage path is unavailable or escapes its root`: The file does not exist under the root, or a link leads out of it.
- `unknown inputs: …`, `missing inputs: …`: The request's `inputs` do not match what the pipeline reads.

### Fix

List the root in `sharedStorageRoots`, and mount the shared volume at the same path in the control plane and in every worker. For the inputs, `GET /v1/pipelines` lists what each pipeline reads.

## 429 and 503 on Synchronous Runs

### Symptoms

- `POST /v1/pipelines/{id}/run` answers 429, 503 or 504.

### Causes

| Answer | Meaning | What to do |
| --- | --- | --- |
| 429 `pipeline_runner_backpressure`, often with `Retry-After` | The runner had no capacity or was not up, or a model had no replica yet. Nothing ran. | Retry after the given seconds. On a cold cluster this repeats until the replicas are up; use `/schedule` instead, which waits. If it never ends, see [A Model Stays Cold](#a-model-stays-cold). To take more runs at once, raise the runner's `max_ongoing_requests`, `max_queued_requests` or `max_replicas`. |
| 503 `pipeline_runner_unavailable`, message `pipeline outcome is unknown` | The connection to the runner broke after the run was sent. The run may have happened. | Check for the output file, then retry. |
| 503 with another code and `retryable: true` | A retryable run failure, such as `model_failed`. | Retry; if it repeats, look up the code [above](#a-run-or-execution-failed). |
| 503 `scheduling_unavailable` on `/schedule` and `/v1/executions` | PostgreSQL does not answer. `/readyz` fails too. | Check the `<release>-postgres` pod and its claim. |
| 504 `run_deadline_exceeded` | The run passed `deadline_at`. | Later deadline, or `/schedule`. |

### Fix

Apply the row that matches the answer.

## Pods Pending, Evicted or Killed

### Symptoms

- A worker pod stays `Pending`, is `Evicted`, or its container is `OOMKilled`.
- The control plane is `OOMKilled` or slow to publish.
- Runs fail with `run_outcome_unknown` or `model_failed` in bursts.

### Causes

| Symptom | Cause | Fix |
| --- | --- | --- |
| A worker pod stays `Pending` | The cluster cannot schedule it: no node with that much CPU, memory or the GPU resource the pod requests, or a namespace quota. | `kubectl describe pod` names the reason. Lower the worker's requests or free capacity. During a Ray image or worker change two Ray clusters exist for a while and both count against the quota. |
| A worker pod is `Evicted`, with an event about `ephemeral-storage` or an `emptyDir` limit | Stitched maps in `TMPDIR` outgrew `tmpDir.size` or the pod's `ephemeral-storage` limit. | Raise both, or lower the runs one worker executes at once ([Deployment Guide](deployment-guide.md#local-disk-for-stitched-maps)). |
| A worker container is `OOMKilled` | The processes on the pod used more memory than its limit. Ray only reserves what `resources.memory_gib` and the runner's `memory` say; it does not enforce it. | Raise the pod's memory limit above the sum of the replicas Ray may place on it plus Ray's overhead, and raise `memory_gib` so Ray places fewer replicas per worker. |
| The control plane is `OOMKilled` or slow to publish | Its limit is 512 MiB by default, and with EMPAIA it reads each score grid and builds the pixelmap from it. | Raise `controlPlane.resources`. |
| Runs fail with `run_outcome_unknown` or `model_failed` in bursts | Worker pods are being replaced under running work: an eviction, an OOM kill, a rollout, or the autoscaler removing a worker. | Find the pod event that matches the time. |

### Fix

Apply the row that matches the symptom.

## EMPAIA Jobs

Background is in [EMPAIA Integration](../architecture/empaia.md).

### Symptoms

- The app does not appear in the installation, or does not change after a catalog change.
- The Job Execution Service gets a 422 or 503 when it submits a job.
- A job fails, and the execution's `error.message` or the control plane's log names EMPAIA.

### Causes

| Symptom | Cause | Fix |
| --- | --- | --- |
| The app does not appear in the installation | Registration is off (`empaia.marketplace.url` empty), or it fails. The control plane logs `EMPAIA app registration failed N time(s), retrying in 60 s: …` with the HTTP status and URL, as a warning at first and as an error from the third failure. | From the third failure on it is a setting, not an outage: check the marketplace URL, the organization ID and the client credentials. A successful registration logs `registered EMPAIA app <id> (<modes>) of pipeline <id>`. |
| After a catalog change the app is unchanged, and the log says `EMPAIA apps of the reloaded catalog are invalid, the previous ones stay: …` | The generated EAD or viewer configuration of a pipeline fails its schema. | Fix the pipeline's `providers.empaia`, usually its `viewer` block. |
| The Job Execution Service gets 422 `EMPAIA api_url is not an allowed AppService` | The job's App Service URL is not listed in `empaia.apiUrls`. With an empty list every job is refused. | List the URL exactly as the installation hands it to jobs. |
| 422 `pipeline '<id>' is not offered in EMPAIA` | The pipeline is not deployed here or has no `providers.empaia`, while an app registered earlier still points at it. | Deploy the pipeline, or let registration retire the app. |
| 422 `EMPAIA credential does not contain a valid expiry` | The job token is not a JWT with an `exp` claim. | An installation problem; the token comes from EMPAIA. |
| 503 `scheduling_unavailable` on submission with `EMPAIA AppService is temporarily unavailable` | The control plane cannot reach the App Service to read the job's configuration. | Check the URL resolves from the control-plane pod; installations that hand out short host names need `empaia.dnsSearches`. |
| The job fails with `EMPAIA slide is not on the slide volume model-service reads` | The slide service gave no path for the slide, or a path outside `EMPAIA_SLIDE_ROOT`. | Mount the installation's slide claim with `empaia.slideVolume`, at the path where the slide service sees it, in the control plane and in every worker file. |
| The job fails with `EMPAIA slide's MIRAX data directory is a link` | A MIRAX slide's data folder is a symbolic link, which could lead off the slide volume. | Store the folder itself beside the `.mrxs` file. |
| The job fails with `EMPAIA input is unavailable on shared storage` | The path the slide service named does not exist in the runner's pod. Retried. | The worker mounts the slide claim at another path than the slide service does. |
| The job fails with `the model scored no part of the slide, so there is no heatmap` | Every tile was filtered out, for example by a tissue mask on an empty region. | Not a fault of the deployment. |
| The execution fails with `empaia_finish_failed` | Publishing the result failed. The message is the App Service's answer in safe words, such as `EMPAIA rejected the job credential` (the token expired or was revoked) or `EMPAIA pixelmap upload failed`. | Read the control plane's log for that `execution_id`. A publication that may have written something is not repeated, so a partly written pixelmap can remain in EMPAIA. |
| The log says `EMPAIA job <id>: ignoring configuration keys the pipeline <id> does not take: …` | The app's configuration in the installation has keys that are not parameters of the pipeline. | Harmless. Remove the keys or fix their names. |

### Fix

Apply the row that matches the symptom.

## Generated Files Are Stale

### Symptoms

- `uv run pytest tests/test_generated.py` fails.

### Causes

A component, a value type or a catalog file changed, and the files generated from them did not: the JSON Schemas in `catalog/.schemas/`, the schema comment at the top of catalog files, or `docs/reference/`.

### Fix

Run the generator ([Helpful Commands](#helpful-commands)) and commit what it writes. `--check` reports staleness without writing.

## Helpful Commands

```bash
# reach the control plane and ask it what it sees
kubectl -n <namespace> port-forward svc/model-service-control-plane 8080:8080
curl localhost:8080/healthz/catalog
curl localhost:8080/healthz/deployments
curl localhost:8080/v1/executions/<execution-id>

# reach Ray Serve, through the Service KubeRay creates for it
kubectl -n <namespace> port-forward svc/model-service-serve-svc 8000:8000
curl localhost:8000/<model-id>/describe   # digest, weights_revision, execution_providers

# per-application status and messages, pods and their events
kubectl -n <namespace> get rayservice model-service -o yaml
kubectl -n <namespace> get pods
kubectl -n <namespace> describe pod <pod>

# control-plane log (picks one of the pods)
kubectl -n <namespace> logs deployment/model-service-control-plane

# check every catalog file and patch, and regenerate schemas and docs/reference/
uv run pytest tests/catalog
PYTHONPATH=src uv run tools/generate.py
```

## Related Guides

- [Deployment Guide](deployment-guide.md)
- [Configuration Reference](configuration-reference.md)
- [HTTP API](http-api.md)
- [Queues and Backpressure](../architecture/queues-and-backpressure.md)
