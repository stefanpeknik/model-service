# HTTP API

Every route of the control plane. The [Quick Start](../get-started/quick-start.md) shows the common path. Terms are in the [Glossary](../glossary.md).

- `GET /v1/models`: List the deployed models.
- `GET /v1/models/{model_id}`: One model
- `GET /v1/pipelines`: List the deployed pipelines
- `POST /v1/pipelines/{pipeline_id}/run`: Run a pipeline and wait for the result
- `POST /v1/pipelines/{pipeline_id}/schedule`: Store a run as an execution and return at once
- `GET /v1/executions/{execution_id}`: One execution
- `POST /v1/executions/lookup`: Many executions in one call
- `POST /v1/executions/{execution_id}/cancel`: Cancel an execution
- `GET /healthz`, `/readyz`, `/healthz/deployments`, `/healthz/catalog`: Health, see [Health Routes](#health-routes)

There is no `GET /v1/pipelines/{pipeline_id}`. Raw inference on one tile goes to the model's own route, see [Available Models and Pipelines](../available-models.md#raw-inference).

## Base URL and Authentication

The control plane is the Service `<release>-control-plane` on port 8080. The examples use:

```bash
export API=http://<release>-control-plane.<namespace>.svc.cluster.local:8080
```

**Authentication is off by default.** Every request is accepted, so the network is the only guard. `src/model_service/http/auth.py` has two hooks for a deployment that needs more:

- `Authenticator`: turns a request into a caller or refuses with `401` `unauthenticated`.
- `Authorizer`: decides whether that caller may perform the route's action, or refuses with `403` `forbidden`.

Each route is tagged with one action:

- `read_catalog`: `GET /v1/models`, `GET /v1/models/{model_id}`, `GET /v1/pipelines`
- `run`: `POST /v1/pipelines/{pipeline_id}/run`
- `schedule`: `POST /v1/pipelines/{pipeline_id}/schedule`
- `read_execution`: `GET /v1/executions/{execution_id}`, `POST /v1/executions/lookup`
- `cancel_execution`: `POST /v1/executions/{execution_id}/cancel`

Every response carries an `X-Request-ID` header, the one you sent or a new one. It is in each of the request's log lines.

## Catalog Routes

### `GET /v1/models`

```bash
curl "$API/v1/models"
```

Returns a list. Each model has:

- `id`: The model's ID, its file name in `catalog/models/`.
- `declaration`: The model file after the environment's patch, as JSON.
- `digest`: SHA-256 of what decides the model's outputs.
- `pipelines`: IDs of the deployed pipelines that call the model.

### `GET /v1/models/{model_id}`

```bash
curl "$API/v1/models/prostate-classifier-1"
```

One model in the same shape. An ID that is not deployed is `404` `unknown_model`.

### `GET /v1/pipelines`

```bash
curl "$API/v1/pipelines"
```

Returns a list. Each pipeline has:

- `id`: The pipeline's ID.
- `summary`: One line saying what it does.
- `inputs`: `{<name>: {"required": <bool>}}`: the files a run names.
- `outputs`: `{<name>: {"format": …, "media_type": …}}`, one entry.
- `parameters`: `{<name>: {"schema": <JSON Schema>, "default": <value>}}`: what a run may set.
- `models`: IDs of the models it calls, in step order.
- `providers`: The file's `providers` block, for example its EMPAIA app.

An example entry is in the [Quick Start](../get-started/quick-start.md#step-1-see-what-is-deployed).

## The Run Request

`/run` and `/schedule` take the same JSON body, apart from the time limit.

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
| `inputs` | yes | One entry per input the pipeline reads: `{"kind": "shared_path", "path": <relative path>}`. Every required input, and no other name. |
| `input_access` | yes | Always `{"kind": "shared_storage", "state": {"root": <directory>}}`. |
| `parameters` | no | Parameters that differ from the defaults, checked against each schema. |
| `output_path` | no | Where the output file goes, relative to the root. Left out, it is `<output name>.<format suffix>` at the root, for example `heatmap.npz`. |
| `deadline_at` | `/run` only, required | When the run must have finished. ISO 8601 with a time zone, in the future. |
| `requested_timeout_seconds` | `/schedule` only, optional | A positive integer. See [Scheduled Run](#scheduled-run). |

Any other key is refused. Rules for the paths:

- `root` must be an existing directory within an allowed root (chart value `sharedStorageRoots`).
- `path` and `output_path` are relative to `root`. An absolute path, a backslash, an empty, `.` or `..` segment, or a symlink out of the root is refused.
- An input must be an existing regular file.
- `output_path` must not be one of the inputs or an existing directory. Missing folders are created. An existing file is replaced.

## Synchronous Run

`POST /v1/pipelines/{pipeline_id}/run`

```bash
curl -X POST "$API/v1/pipelines/prostate-heatmap/run" \
  -H "Content-Type: application/json" \
  -d '{
        "inputs": {"slide": {"kind": "shared_path", "path": "slides/a.mrxs"}},
        "input_access": {"kind": "shared_storage", "state": {"root": "/mnt/data"}},
        "output_path": "out/a-heatmap.npz",
        "deadline_at": "2026-12-05T12:00:00Z"
      }'
```

Returns when the run has finished. Nothing is stored or retried, and a disconnect abandons the run. Success is `200` with a [result](#results), as in the [Quick Start](../get-started/quick-start.md#step-3-poll-until-it-finishes).

Other answers, all in the [error envelope](#errors):

| Status | Code | When |
| --- | --- | --- |
| `404` | `unknown_pipeline` | No deployed pipeline has this ID. |
| `422` | `invalid_request` | The body, a parameter, the inputs, the root, a path or the deadline is not acceptable. |
| `429` | `pipeline_runner_backpressure` | The runner has no capacity, or a model has no replica ready yet. Retryable, with a `Retry-After` header when the runner gave one. |
| `503` | `pipeline_runner_unavailable` | The connection to the runner failed, so the run may have happened, or the runner was not configured yet. Retryable. |
| `503`, `504`, `502`, `500` | a [run failure code](troubleshooting.md#a-run-or-execution-failed) | The run started and failed. `503` when `retryable` is true, otherwise the status that list gives. |

## Scheduled Run

`POST /v1/pipelines/{pipeline_id}/schedule`

```bash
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

The control plane checks the request, stores an execution and answers at once. The scheduler runs it and retries it after a retryable failure.

**The `Idempotency-Key` header is required** and must be a UUID:

- the first request with a key creates an execution and answers `202`;
- the same request with the same key answers `200` with the same execution;
- the same key with a different pipeline, body or timeout answers `409` `schedule_conflict`.

**The deadline** is the time of admission plus `requested_timeout_seconds`. Left out, the timeout is `DEFAULT_DEADLINE_SECONDS` (six hours). A larger request is cut down to `MAXIMUM_DEADLINE_SECONDS` (24 hours). An execution not finished by its deadline fails with `execution_deadline_exceeded`.

Both `202` and `200` return:

```json
{
  "execution": {
    "id": "d91a79b3-4c14-49e7-8131-d31304e96543",
    "pipeline_id": "prostate-heatmap",
    "models": ["prostate-classifier-1"],
    "pipeline_digest": "96e557d023f45c14f217bbf3f36a5f9496e95ca52f889b791522e686eae13fb4",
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
| `422` | `invalid_request` | The header is missing or not a UUID, or the body, a parameter, the inputs, the root or a path is not acceptable. |
| `503` | `scheduling_unavailable` | The database does not answer. Retryable, and safe to repeat with the same key. |

The execution keeps the pipeline as resolved at admission. A later catalog change does not change what it computes.

## Executions

### The Execution

- `id`, `pipeline_id`, `models`: The execution, its pipeline and the models that pipeline calls.
- `pipeline_digest`: SHA-256 of the resolved document stored at admission.
- `status`: `queued`, `running`, `succeeded`, `failed` or `cancelled`. The last three are final.
- `parameters`: Every parameter the run uses, defaults included, fixed at admission.
- `result`: The [result](#results), only when `succeeded`. Otherwise `null`.
- `error`: `{"code": …, "message": …}`, only when `failed`. Otherwise `null`.
- `provider_pending`: `true` while a failure or cancellation still has to be cleaned up or reported.

An execution can move from `running` back to `queued`, before a retry and while it waits for a model replica.

### `GET /v1/executions/{execution_id}`

```bash
curl "$API/v1/executions/d91a79b3-4c14-49e7-8131-d31304e96543"
```

Returns the execution. An unknown ID is `404` `unknown_execution`.

### `POST /v1/executions/lookup`

```bash
curl -X POST "$API/v1/executions/lookup" \
  -H "Content-Type: application/json" \
  -d '{"ids": ["d91a79b3-4c14-49e7-8131-d31304e96543", "cdac6791-0baa-4db3-999b-240b049a873a"]}'
```

Returns the executions in the order asked, leaving out unknown IDs. More than 1000 `ids` is `422`.

### `POST /v1/executions/{execution_id}/cancel`

```bash
curl -X POST "$API/v1/executions/d91a79b3-4c14-49e7-8131-d31304e96543/cancel"
```

Cancels an unfinished execution and returns it as `cancelled`. Nothing a stopped attempt wrote reaches `output_path`. An execution that already ended is returned unchanged. An unknown ID is `404` `unknown_execution`.

All three routes answer `503` `scheduling_unavailable` when the database does not answer.

## Results

What `/run` returns and what a succeeded execution holds in `result`.

- `outputs`: `{<output name>: {"path": …, "media_type": …}}`, one entry. `path` is the file's absolute path on the server's mount. `media_type` is the data format's versioned media type.
- `models`: `{<model id>: {"digest": …, "weights_revision": …, "execution_providers": […]}}`: what each model reported when the run started.

`weights_revision` names the weights the replica loaded. `execution_providers` lists what the runtime runs on in priority order, so a fallback from the GPU to the CPU shows.

The result carries the path, not the bytes. Read the file from the shared storage. [Data Formats](../reference/formats.md) describes each format.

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

`code` is stable and meant for programs. `message` is for people and safe to show. `retryable` says whether the same request may succeed later.

A run that started and failed carries a run failure code: `/run` answers it with a status, a failed execution holds it in `error.code`. The scheduler adds codes of its own. Both lists, with what to do, are in [Troubleshooting](troubleshooting.md#a-run-or-execution-failed).

A retryable failure is retried until `PROCESSING_ATTEMPTS` are used up. The execution then fails with the last attempt's code, see [Request Lifecycle](../architecture/request-lifecycle.md).

## Health Routes

`GET /healthz`, `/readyz`, `/healthz/deployments` and `/healthz/catalog` are never guarded. What each answers is in [Troubleshooting](troubleshooting.md#quick-triage-checklist).

## EMPAIA Routes

The control plane also serves `POST /v1/empaia/pipelines/{pipeline_id}` and `GET` and `DELETE` on `/v1/empaia/executions/{execution_id}`. EMPAIA's Job Execution Service calls them. See [EMPAIA Integration](../architecture/empaia.md).

## Related Guides

- [Quick Start](../get-started/quick-start.md)
- [Troubleshooting](troubleshooting.md)
- [Request Lifecycle](../architecture/request-lifecycle.md)
- [Data Formats](../reference/formats.md)
