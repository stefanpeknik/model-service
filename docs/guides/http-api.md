# HTTP API

Every route of the control plane, with its request, its answers and its error
codes. The [Quick Start](../get-started/quick-start.md) shows the common path
through them. Terms are in the [Glossary](../glossary.md).

| Method and path | What it does |
| --- | --- |
| `GET /v1/models` | List the deployed models |
| `GET /v1/models/{model_id}` | One model |
| `GET /v1/pipelines` | List the deployed pipelines |
| `POST /v1/pipelines/{pipeline_id}/run` | Run a pipeline and wait for the result |
| `POST /v1/pipelines/{pipeline_id}/schedule` | Store a run as an execution and return at once |
| `GET /v1/executions/{execution_id}` | One execution |
| `POST /v1/executions/lookup` | Many executions in one call |
| `POST /v1/executions/{execution_id}/cancel` | Cancel an execution |
| `GET /healthz`, `/readyz`, `/healthz/deployments`, `/healthz/catalog` | Health |

There is no `GET /v1/pipelines/{pipeline_id}`. The list holds everything about
each pipeline.

Raw inference on one tile is not part of this API. It goes to the model's own
route on Ray Serve, described in
[Available Models and Pipelines](../available-models.md#raw-inference).

## Base URL and authentication

The control plane listens on port 8080. The chart exposes it inside the
cluster as the Service `<release>-control-plane`. The examples use:

```sh
export API=http://<release>-control-plane.<namespace>.svc.cluster.local:8080
```

**Authentication is off by default.** The service as shipped accepts every
request as anonymous and allows every action, so the network is the only
guard. The code has two hooks for a deployment that needs more, in
`src/model_service/http/auth.py`:

- an `Authenticator` turns a request into a caller or refuses it with `401`
  `unauthenticated` and the header `WWW-Authenticate: Bearer`;
- an `Authorizer` decides whether that caller may perform the route's action,
  and refuses with `403` `forbidden`.

Each route is tagged with one action, which is what an `Authorizer` sees:

| Action | Routes |
| --- | --- |
| `read_catalog` | `GET /v1/models`, `GET /v1/models/{model_id}`, `GET /v1/pipelines` |
| `run` | `POST /v1/pipelines/{pipeline_id}/run` |
| `schedule` | `POST /v1/pipelines/{pipeline_id}/schedule` |
| `read_execution` | `GET /v1/executions/{execution_id}`, `POST /v1/executions/lookup` |
| `cancel_execution` | `POST /v1/executions/{execution_id}/cancel` |

The health routes are never guarded.

Every response carries an `X-Request-ID` header. The control plane takes the
one you send or makes one, and writes it into each of the request's log
lines.

## Catalog routes

### `GET /v1/models`

```sh
curl "$API/v1/models"
```

Returns a list. Each model has:

| Field | Meaning |
| --- | --- |
| `id` | The model's ID, its file name in `catalog/models/`. |
| `declaration` | The model file after the environment's patch, as JSON. |
| `digest` | SHA-256 of what decides the model's outputs. A run's result repeats it. |
| `pipelines` | IDs of the deployed pipelines that call the model. |

### `GET /v1/models/{model_id}`

```sh
curl "$API/v1/models/prostate-classifier-1"
```

One model in the same shape. An ID that is not deployed is `404`
`unknown_model`.

### `GET /v1/pipelines`

```sh
curl "$API/v1/pipelines"
```

Returns a list. Each pipeline has:

| Field | Meaning |
| --- | --- |
| `id` | The pipeline's ID, also the path segment of its run routes. |
| `summary` | One line saying what it does. |
| `inputs` | `{<name>: {"required": <bool>}}`: the files a run names. `slide` is always there. |
| `outputs` | `{<name>: {"format": …, "media_type": …}}`. A pipeline writes one output, so this has one entry. |
| `parameters` | `{<name>: {"schema": <JSON Schema>, "default": <value>}}`: what a run may set. |
| `models` | IDs of the models it calls, in step order. |
| `providers` | The file's `providers` block, for example its EMPAIA app. Empty for none. |

An example entry is in the
[Quick Start](../get-started/quick-start.md#1-see-what-is-deployed). The
formats are described in [Data formats](../reference/formats.md).

## The run request

`/run` and `/schedule` take the same JSON body, apart from how each bounds
the run's time.

```json
{
  "inputs": {
    "slide": {"kind": "shared_path", "path": "slides/a.mrxs"}
  },
  "input_access": {"kind": "shared_storage", "state": {"root": "/mnt/data"}},
  "parameters": {"stride_fraction": 1.0},
  "output_path": "out/a-heatmap.npz"
}
```

| Field | Required | Meaning |
| --- | --- | --- |
| `inputs` | yes | One entry per input the pipeline reads: `{"kind": "shared_path", "path": <relative path>}`. Every required input must be there, and no name the pipeline does not list. |
| `input_access` | yes | How the runner reaches the files. For this API always `{"kind": "shared_storage", "state": {"root": <directory>}}`. |
| `parameters` | no | Values for the pipeline's parameters that differ from the defaults. Each is checked against the parameter's schema. |
| `output_path` | no | Where the output file goes, relative to the root. Left out, it is `<output name>.<format suffix>` at the root, for example `heatmap.npz`. |
| `deadline_at` | `/run` only, required | When the run must have finished. ISO 8601 with a time zone, such as `2026-12-05T12:00:00Z`. It must lie in the future. |
| `requested_timeout_seconds` | `/schedule` only, optional | A positive integer. See [Scheduled run](#scheduled-run). |

A key that is not in this table is refused.

Rules for the paths:

- `root` must be an existing directory within a root the deployment allows
  (the chart value `sharedStorageRoots`).
- `path` and `output_path` are relative to `root`. An absolute path, a
  backslash, or an empty, `.` or `..` segment is refused, and so is a path
  that leaves the root through a symlink.
- An input must be an existing regular file.
- `output_path` must not be one of the inputs or an existing directory.
  Missing folders are created. An existing file is replaced.

## Synchronous run

`POST /v1/pipelines/{pipeline_id}/run`

```sh
curl -X POST "$API/v1/pipelines/prostate-heatmap/run" \
  -H "Content-Type: application/json" \
  -d '{
        "inputs": {"slide": {"kind": "shared_path", "path": "slides/a.mrxs"}},
        "input_access": {"kind": "shared_storage", "state": {"root": "/mnt/data"}},
        "output_path": "out/a-heatmap.npz",
        "deadline_at": "2026-12-05T12:00:00Z"
      }'
```

The call returns when the run has finished. Nothing is stored and nothing is
retried. If the client disconnects, the run is abandoned. A finished run
answers `200` with a [result](#results):

```json
{
  "outputs": {
    "heatmap": {
      "path": "/mnt/data/out/a-heatmap.npz",
      "media_type": "application/vnd.rationai.score-grid+npz; version=1"
    }
  },
  "models": {
    "prostate-classifier-1": {
      "digest": "ec9a6c8da357bba1c83e9e85ae90d38c2567da8357c9fc8eac0403fb662967ad",
      "weights_revision": "<what the loader fetched>",
      "execution_providers": ["TensorrtExecutionProvider", "CUDAExecutionProvider", "CPUExecutionProvider"]
    }
  }
}
```

Other answers, all in the [error envelope](#errors):

| Status | Code | When |
| --- | --- | --- |
| `404` | `unknown_pipeline` | No deployed pipeline has this ID. |
| `422` | `invalid_request` | The body, a parameter, the inputs, the root, a path or the deadline is not acceptable. |
| `429` | `pipeline_runner_backpressure` | The runner has no capacity, or a model has no replica ready yet. Retryable. A `Retry-After` header in seconds is set when the runner gave one. |
| `503` | `pipeline_runner_unavailable` | The connection to the runner failed after the run was sent, so the run may have happened. Or the runner's replica was not configured yet. Retryable. |
| `503` | a run failure code with `retryable: true` | For example `model_failed` or `model_contract_mismatch`. |
| `504` | `run_deadline_exceeded` | `deadline_at` passed. |
| `502` | `invalid_model_output` | A model returned something that breaks its declared output. |
| `500` | `run_internal_error` and other final failures | Sending the request again will fail again. |

## Scheduled run

`POST /v1/pipelines/{pipeline_id}/schedule`

```sh
curl -X POST "$API/v1/pipelines/prostate-heatmap/schedule" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: 9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d" \
  -d '{
        "inputs": {"slide": {"kind": "shared_path", "path": "slides/a.mrxs"}},
        "input_access": {"kind": "shared_storage", "state": {"root": "/mnt/data"}},
        "parameters": {"stride_fraction": 1.0},
        "output_path": "out/a-heatmap.npz",
        "requested_timeout_seconds": 3600
      }'
```

The control plane checks the request, stores an execution in PostgreSQL and
answers at once. The scheduler then runs it, retries it after a retryable
failure and survives restarts of every component.

**The `Idempotency-Key` header is required** and must be a UUID. It names the
submission:

- the first request with a key creates an execution and answers `202`;
- the same request with the same key answers `200` with the same execution,
  so a client that lost the first answer can send it again;
- the same key with a different pipeline, body or timeout answers `409`
  `schedule_conflict`.

**The deadline** is the time of admission plus `requested_timeout_seconds`.
Left out, the timeout is the deployment's `DEFAULT_DEADLINE_SECONDS`, six
hours unless changed. A larger request is cut down to
`MAXIMUM_DEADLINE_SECONDS`, 24 hours unless changed. An execution that has
not finished by its deadline fails with `execution_deadline_exceeded`.

Both `202` and `200` return:

```json
{
  "execution": {
    "id": "d91a79b3-4c14-49e7-8131-d31304e96543",
    "pipeline_id": "prostate-heatmap",
    "models": ["prostate-classifier-1"],
    "pipeline_digest": "6a114db81278a10151d1b7e2883c0d36bedc864c3e83b316ae3bb695eed03130",
    "status": "queued",
    "parameters": {"stride_fraction": 1.0, "min_valid_fraction": 0.0},
    "result": null,
    "error": null,
    "provider_pending": false
  },
  "created": true
}
```

`created` is `false` on a repeat.

| Status | Code | When |
| --- | --- | --- |
| `404` | `unknown_pipeline` | No deployed pipeline has this ID. |
| `409` | `schedule_conflict` | The key was used for a different request. |
| `422` | `invalid_request` | The header is missing or not a UUID, or the body, a parameter, the inputs, the root or a path is not acceptable. |
| `503` | `scheduling_unavailable` | The database does not answer. Retryable, and safe to repeat with the same key. |

The pipeline is resolved with the request's parameters when it is admitted,
and the execution keeps that resolved document. A later change of the catalog
does not change what the execution computes.

## Executions

### The execution

| Field | Meaning |
| --- | --- |
| `id` | The execution's ID. |
| `pipeline_id` | The pipeline it runs. |
| `models` | The models that pipeline calls. |
| `pipeline_digest` | SHA-256 of the resolved document stored at admission. |
| `status` | `queued`, `running`, `succeeded`, `failed` or `cancelled`. The last three are final. |
| `parameters` | Every parameter the run uses, defaults included, fixed at admission. |
| `result` | The [result](#results), only when `succeeded`. Otherwise `null`. |
| `error` | `{"code": …, "message": …}`, only when `failed`. Otherwise `null`. |
| `provider_pending` | `true` while a failure or cancellation still has to be cleaned up or reported. For this API that is the removal of the run's working files. |

An execution can move from `running` back to `queued`. That happens before a
retry and while it waits for a model replica to start.

### `GET /v1/executions/{execution_id}`

```sh
curl "$API/v1/executions/d91a79b3-4c14-49e7-8131-d31304e96543"
```

Returns the execution. An unknown ID is `404` `unknown_execution`.

### `POST /v1/executions/lookup`

```sh
curl -X POST "$API/v1/executions/lookup" \
  -H "Content-Type: application/json" \
  -d '{"ids": ["d91a79b3-4c14-49e7-8131-d31304e96543", "cdac6791-0baa-4db3-999b-240b049a873a"]}'
```

Returns a list of executions in the order asked. IDs that do not exist are
left out, without an error. `ids` holds at most 1000 entries. More is `422`.

### `POST /v1/executions/{execution_id}/cancel`

```sh
curl -X POST "$API/v1/executions/d91a79b3-4c14-49e7-8131-d31304e96543/cancel"
```

Cancels an execution that has not finished and returns it with the status
`cancelled`. A running attempt is stopped, and nothing it wrote reaches
`output_path`. Cancelling an
execution that already ended changes nothing and returns it as it is. An
unknown ID is `404` `unknown_execution`.

All three routes answer `503` `scheduling_unavailable` when the database does
not answer.

## Results

A result is what `/run` returns and what a succeeded execution holds in
`result`.

| Field | Meaning |
| --- | --- |
| `outputs` | `{<output name>: {"path": …, "media_type": …}}`, one entry. `path` is the absolute path of the file on the server's mount. `media_type` is the data format's versioned media type. |
| `models` | `{<model id>: {"digest": …, "weights_revision": …, "execution_providers": […]}}`: what each model reported when the run started. Empty for a pipeline that calls no model. |

`weights_revision` names the weights the replica loaded, for example a
Hugging Face repository and commit. `execution_providers` lists what the
runtime runs on, such as ONNX Runtime's providers in priority order, so a
model that fell back from the GPU to the CPU shows here.

The result carries the path and not the bytes. Read the file from the shared
storage. [Data formats](../reference/formats.md) describes each format.

## Errors

Every error of the `/v1` routes has one shape:

```json
{
  "detail": {
    "code": "invalid_request",
    "message": "missing inputs: slide",
    "retryable": false
  }
}
```

`code` is stable and meant for programs. `message` is written for people and
safe to show. `retryable` says whether the same request may succeed later.

### API codes

| Code | Status | Meaning |
| --- | --- | --- |
| `invalid_request` | `422` | The request is malformed or does not fit the pipeline or the storage. |
| `unknown_model` | `404` | No deployed model has this ID. |
| `unknown_pipeline` | `404` | No deployed pipeline has this ID. |
| `unknown_execution` | `404` | No execution has this ID. |
| `schedule_conflict` | `409` | The idempotency key was used for a different request. |
| `scheduling_unavailable` | `503` | The database does not answer. Retryable. |
| `pipeline_runner_backpressure` | `429` | A synchronous run found no capacity. Retryable. |
| `pipeline_runner_unavailable` | `503` | A synchronous run could not reach the runner, or its outcome is unknown. Retryable. |
| `unauthenticated` | `401` | Only when a deployment has added authentication. |
| `forbidden` | `403` | Only when a deployment has added authorization. |

### Run failure codes

Why a run failed. A synchronous run answers them with the status shown. A
failed execution holds them in `error.code`.

| Code | Status on `/run` | Meaning |
| --- | --- | --- |
| `run_deadline_exceeded` | `504` | The run did not finish by its deadline. |
| `model_failed` | `503` | A model could not be reached, or a call to it failed three times. Retryable. |
| `model_contract_mismatch` | `503` | A model's replica runs another declaration or other weights than the pipeline was resolved with. Retryable, because Ray may still be rolling out a catalog change. |
| `invalid_model_output` | `502` | A model's output has the wrong shape or type, a value that is not finite, or a value outside the declared range. |
| `input_unavailable` | `503` or `500` | An input could not be fetched. Raised for EMPAIA jobs only. |
| `run_internal_error` | `500` | Anything else that went wrong in the runner. |

### Execution error codes

The scheduler fails an execution with these, beside the run failure codes
above.

| Code | Meaning |
| --- | --- |
| `execution_deadline_exceeded` | The execution's deadline passed. |
| `processing_attempts_exhausted` | Attempts kept getting lost, for example to restarts, until none were left. |
| `run_outcome_unknown` | The connection to the runner failed during the last attempt, so it is not known whether that run finished. |
| `invalid_run_request` | The runner refused the stored request, for example because an input file disappeared after admission. |
| `output_unavailable` | The run finished but its file could not be moved to `output_path`. |
| `provider_finish_attempts_exhausted` | Delivering the result kept getting interrupted until no attempt was left. |
| `provider_finish_outcome_unknown` | Delivering the result was interrupted after it began. Does not occur for runs of this API. |
| `protected_context_unreadable` | The execution's stored state cannot be decrypted, for example after the key changed. |
| `stored_execution_undecodable` | The execution's stored record cannot be read by this version of the service. |

A retryable failure is retried up to the deployment's `PROCESSING_ATTEMPTS`.
When the last attempt fails too, the execution fails with that attempt's
code. [Request Lifecycle](../architecture/request-lifecycle.md) explains
attempts and retries.

## Health routes

These answer plain JSON, not the error envelope, except `/readyz`.

| Route | `200` | `503` |
| --- | --- | --- |
| `GET /healthz` | `{"status": "ok"}` | `{"status": "worker stopped"}` or `{"status": "catalog watcher stopped"}`. The process can no longer run executions or pick up catalog changes. The chart uses this as the liveness probe. |
| `GET /readyz` | `{"status": "ok"}` | Error envelope with `scheduling_unavailable`: the database does not answer. The chart uses this as the readiness probe. |
| `GET /healthz/deployments` | `{"status": "ready", "missing_routes": []}` | `{"status": "missing_applications", "missing_routes": ["/episeg-1"]}` when Ray Serve lacks the route of a model or of the runner, or `{"status": "unreachable", …}` when Ray Serve does not answer. |
| `GET /healthz/catalog` | `{"status": "loaded", "error": null}` | `{"status": "reload_failed", "error": "<catalog error>"}`: the mounted catalog did not load, and the control plane keeps serving the one before it. |

`/healthz/deployments` compares the catalog with the routes Ray Serve
exposes. A present route means the application is deployed. It does not mean
a replica is running, since models may scale to zero.

```sh
curl "$API/healthz/deployments"
curl "$API/healthz/catalog"
```

## EMPAIA routes

The control plane also serves
`POST /v1/empaia/pipelines/{pipeline_id}` and `GET` and `DELETE` on
`/v1/empaia/executions/{execution_id}`. EMPAIA's Job Execution Service calls
them, not people, and every job is refused unless the deployment enables
EMPAIA. See [EMPAIA Integration](../architecture/empaia.md).
