# Quick Start

This page takes you from nothing to a heatmap of one slide, using `curl`
against a Model Service that is already deployed. Deploying one is the
[Deployment Guide](../guides/deployment-guide.md).

There is no one-command local server. The control plane needs PostgreSQL, and
the models need Ray Serve and their weights, so a deployed instance is the
realistic place to start. To work on the code without one, see
[Development Setup](../guides/development.md).

## What you need

- **The control plane's URL.** The chart creates a ClusterIP Service named
  `<release>-control-plane` on port 8080. From inside the cluster that is
  `http://<release>-control-plane.<namespace>.svc.cluster.local:8080`. From
  your machine, forward the port:

    ```sh
    kubectl port-forward -n <namespace> svc/<release>-control-plane 8080:8080
    ```

- **A slide on shared storage.** A run reads its slide from a file system
  mounted in the cluster, below a root the deployment allows. Ask whoever
  operates the instance for an allowed root (the chart value
  `sharedStorageRoots`) and put the slide under it. The examples use the root
  `/mnt/data` and the slide `slides/a.mrxs` below it.
- **`curl` and `uuidgen`.** To look at the result you also need Python with
  NumPy and read access to the same storage.

The examples keep the URL in a variable:

```sh
export API=http://localhost:8080
```

By default the API asks for no credentials. A deployment can add its own
check, see [HTTP API](../guides/http-api.md#base-url-and-authentication).

## 1. See what is deployed

```sh
curl "$API/v1/pipelines"
```

The reply lists every deployed pipeline. One entry looks like this, with
`parameters` and `providers` shortened:

```json
{
  "id": "prostate-heatmap",
  "summary": "Scores each tile of a prostate slide into a heatmap.",
  "inputs": {
    "slide": {"required": true},
    "region_of_interest": {"required": false}
  },
  "outputs": {
    "heatmap": {
      "format": "score_grid",
      "media_type": "application/vnd.rationai.score-grid+npz; version=1"
    }
  },
  "parameters": {
    "stride_fraction": {
      "schema": {"type": "number", "minimum": 0.0625, "maximum": 1},
      "default": 0.5
    }
  },
  "models": ["prostate-classifier-1"],
  "providers": {}
}
```

`inputs` says which files a run must name, `outputs` which file it writes and
in which data format, and `parameters` what you may change per run.
`GET /v1/models` lists the models the same way.
[Available Models and Pipelines](../available-models.md) describes what each
one computes.

## 2. Schedule a run

A whole slide takes minutes, and longer when a model's replica has to start
first. Scheduling stores the run as an execution, returns at once, and lets
you poll.

```sh
curl -X POST "$API/v1/pipelines/prostate-heatmap/schedule" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: $(uuidgen)" \
  -d '{
        "inputs": {"slide": {"kind": "shared_path", "path": "slides/a.mrxs"}},
        "input_access": {"kind": "shared_storage", "state": {"root": "/mnt/data"}},
        "output_path": "out/a-heatmap.npz"
      }'
```

- `input_access.state.root` is the directory every path in the request is
  relative to. It must lie within an allowed root.
- `inputs.slide.path` and `output_path` are relative to that root. Absolute
  paths and `..` are refused.
- `Idempotency-Key` is a UUID you choose. Sending the same request with the
  same key again returns the same execution instead of starting a second run.

The answer is `202 Accepted` with the new execution:

```json
{
  "execution": {
    "id": "d91a79b3-4c14-49e7-8131-d31304e96543",
    "pipeline_id": "prostate-heatmap",
    "models": ["prostate-classifier-1"],
    "pipeline_digest": "6a114db81278a10151d1b7e2883c0d36bedc864c3e83b316ae3bb695eed03130",
    "status": "queued",
    "parameters": {"stride_fraction": 0.5, "min_valid_fraction": 0.0},
    "result": null,
    "error": null,
    "provider_pending": false
  },
  "created": true
}
```

A `422` with the code `invalid_request` means the request does not fit the
pipeline or the storage. The `message` says which part, for example a slide
that does not exist or a root the server does not allow.

## 3. Poll until it finishes

```sh
curl "$API/v1/executions/d91a79b3-4c14-49e7-8131-d31304e96543"
```

`status` moves from `queued` to `running` and ends as `succeeded`, `failed`
or `cancelled`. A run can go back to `queued` while it waits for a model
replica or before a retry. Once it has succeeded, `result` names the file:

```json
{
  "status": "succeeded",
  "result": {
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
}
```

`path` is the file as the server sees it. `models` records what each model
ran: its digest, its weights and what the runtime ran on, so a fallback from
the GPU shows.

A failed execution has an `error` with a `code` and a `message` instead. The
codes are listed in [HTTP API](../guides/http-api.md#errors).

To stop a run that has not finished:

```sh
curl -X POST "$API/v1/executions/d91a79b3-4c14-49e7-8131-d31304e96543/cancel"
```

## 4. Read the output

The file appears at `output_path` only after the run has succeeded. A failed
or cancelled run leaves that path as it was.

`prostate-heatmap` writes a `score_grid`, which is a NumPy `.npz` archive:

```python
import numpy as np

grid = np.load("/mnt/data/out/a-heatmap.npz")
scores = grid["values"]   # float32, (channels, rows, columns), 0..1
scored = grid["scored"]   # bool, (rows, columns): False where no tile was analysed
print(scores.shape, float(scores[0][scored].mean()))
```

The embedding pipelines write an `embedding_table`, an HDF5 file.
[Data formats](../reference/formats.md) describes every array in both.

## 5. Change a parameter

Step 1 showed each pipeline's parameters with their defaults and limits. Put
the ones you want to change in `parameters`. With `stride_fraction` at 1 the
tiles sit side by side instead of overlapping by half. The run takes about a
quarter of the time and the heatmap is coarser.

```sh
curl -X POST "$API/v1/pipelines/prostate-heatmap/schedule" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: $(uuidgen)" \
  -d '{
        "inputs": {"slide": {"kind": "shared_path", "path": "slides/a.mrxs"}},
        "input_access": {"kind": "shared_storage", "state": {"root": "/mnt/data"}},
        "parameters": {"stride_fraction": 1.0},
        "output_path": "out/a-heatmap-coarse.npz"
      }'
```

A value outside the limits, or a name the pipeline does not declare, is a
`422`. The execution's `parameters` shows every value the run uses, defaults
included.

## Run and wait instead

`POST /v1/pipelines/<id>/run` takes the same body plus a deadline, holds the
connection open and answers with the `result` directly. It stores nothing and
retries nothing, and the run stops if you disconnect. It suits small slides
and scripts that can wait.

```sh
curl -X POST "$API/v1/pipelines/prostate-heatmap/run" \
  -H "Content-Type: application/json" \
  -d '{
        "inputs": {"slide": {"kind": "shared_path", "path": "slides/a.mrxs"}},
        "input_access": {"kind": "shared_storage", "state": {"root": "/mnt/data"}},
        "output_path": "out/a-heatmap.npz",
        "deadline_at": "'"$(date -u -d '+30 minutes' +%Y-%m-%dT%H:%M:%SZ)"'"
      }'
```

The `date` call is GNU `date`. A `429` or `503` here means the service is
busy or a replica is still starting. Send the request again later, or
schedule the run and let the service do the waiting.

## Next

- [HTTP API](../guides/http-api.md): every route, field, status and error
  code.
- [Available Models and Pipelines](../available-models.md): what is in the
  catalog, and how to send one tile straight to a model.
- [Adding a model](../guides/adding-models.md) and
  [Adding a pipeline](../guides/adding-pipelines.md): put your own into the
  catalog.
- [Request Lifecycle](../architecture/request-lifecycle.md): what happens
  between the request and the file.
