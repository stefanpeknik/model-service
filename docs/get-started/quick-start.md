# Quick Start

In this tutorial, you will get a heatmap of one slide with `curl`, from a Model Service that is already deployed ([Deployment Guide](../guides/deployment-guide.md)).

There is no one-command local server. To work on the code without a deployment, see [Development Setup](../guides/development.md).

## Prerequisites

- **The control plane's URL.** Inside the cluster it is `http://<release>-control-plane.<namespace>.svc.cluster.local:8080`. From your machine, forward the port:

    ```bash
    kubectl port-forward -n <namespace> svc/<release>-control-plane 8080:8080
    ```

- **A slide on shared storage.** Put the slide under one of the roots the deployment allows (chart value `sharedStorageRoots`). The examples use the root `/mnt/data` and the slide `slides/a.mrxs` below it.
- **`curl` and `uuidgen`.** Reading the result needs Python with NumPy and access to the same storage.

```bash
export API=http://localhost:8080
```

By default the API asks for no credentials, see [HTTP API](../guides/http-api.md#base-url-and-authentication).

---

## Step 1: See What Is Deployed

```bash
curl "$API/v1/pipelines"
```

One entry of the reply, shortened:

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
      "schema": {"type": "number", "minimum": 0.0625, "maximum": 1, "multipleOf": 0.0625},
      "default": 0.5
    }
  },
  "models": ["prostate-classifier-1"],
  "providers": {"empaia": {}}
}
```

`inputs` are the files a run must name, `outputs` the file it writes, and `parameters` what you may change per run. `GET /v1/models` lists the models. [Available Models and Pipelines](../available-models.md) describes what each one computes.

---

## Step 2: Schedule a Run

A whole slide takes minutes. Scheduling stores the run as an execution and returns at once.

```bash
curl -X POST "$API/v1/pipelines/prostate-heatmap/schedule" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: $(uuidgen)" \
  -d '{
        "inputs": {"slide": {"kind": "shared_path", "path": "slides/a.mrxs"}},
        "input_access": {"kind": "shared_storage", "state": {"root": "/mnt/data"}},
        "output_path": "out/a-heatmap.npz"
      }'
```

- `input_access.state.root`: the directory every path in the request is relative to. It must lie within an allowed root.
- `inputs.slide.path`, `output_path`: relative to that root. Absolute paths and `..` are refused.
- `Idempotency-Key`: a UUID you choose. The same request with the same key returns the same execution instead of starting a second run.

The answer is `202 Accepted` with the new execution:

```json
{
  "execution": {
    "id": "d91a79b3-4c14-49e7-8131-d31304e96543",
    "pipeline_id": "prostate-heatmap",
    "models": ["prostate-classifier-1"],
    "pipeline_digest": "96e557d023f45c14f217bbf3f36a5f9496e95ca52f889b791522e686eae13fb4",
    "status": "queued",
    "parameters": {"stride_fraction": 0.5, "min_valid_fraction": 0.0},
    "result": null,
    "error": null,
    "provider_pending": false
  },
  "created": true
}
```

A `422` with the code `invalid_request` means the request does not fit the pipeline or the storage. The `message` says which part.

---

## Step 3: Poll Until It Finishes

```bash
curl "$API/v1/executions/d91a79b3-4c14-49e7-8131-d31304e96543"
```

`status` moves from `queued` to `running` and ends as `succeeded`, `failed` or `cancelled`. It can return to `queued` while waiting for a model replica or a retry. Once it has succeeded, `result` names the file:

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
        "digest": "d79f2f99e5c0085e06b0cfcccc0d63a27ef323764ad030e1461420048f6ce001",
        "weights_revision": "<what the loader fetched>",
        "execution_providers": ["TensorrtExecutionProvider", "CUDAExecutionProvider", "CPUExecutionProvider"]
      }
    }
  }
}
```

`path` is the file as the server sees it. `models` records what each model ran on, so a fallback from the GPU shows.

A failed execution has an `error` with a `code` and a `message` instead, listed in [Troubleshooting](../guides/troubleshooting.md#a-run-or-execution-failed).

To stop a run:

```bash
curl -X POST "$API/v1/executions/d91a79b3-4c14-49e7-8131-d31304e96543/cancel"
```

---

## Step 4: Read the Output

The file appears at `output_path` only after the run has succeeded. `prostate-heatmap` writes a `score_grid`, a NumPy `.npz` archive:

```python
import numpy as np

grid = np.load("/mnt/data/out/a-heatmap.npz")
scores = grid["values"]   # float32, (channels, rows, columns), 0..1
scored = grid["scored"]   # bool, (rows, columns): False where no tile was analysed
print(scores.shape, float(scores[0][scored].mean()))
```

The embedding pipelines write an `embedding_table`, an HDF5 file. [Data Formats](../reference/formats.md) describes every array in both.

---

## Step 5: Change a Parameter

Put the parameters you want to change in `parameters`. With `stride_fraction` at 1 the tiles sit side by side instead of overlapping by half: about a quarter of the time, and a coarser heatmap.

```bash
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

A value the schema refuses, or a name the pipeline does not declare, is a `422`. The execution's `parameters` shows every value the run uses, defaults included.

---

## Step 6: Run and Wait Instead

`POST /v1/pipelines/<id>/run` takes the same body plus a deadline, holds the connection open and answers with the `result`. It stores nothing, retries nothing, and stops if you disconnect.

```bash
curl -X POST "$API/v1/pipelines/prostate-heatmap/run" \
  -H "Content-Type: application/json" \
  -d '{
        "inputs": {"slide": {"kind": "shared_path", "path": "slides/a.mrxs"}},
        "input_access": {"kind": "shared_storage", "state": {"root": "/mnt/data"}},
        "output_path": "out/a-heatmap.npz",
        "deadline_at": "'"$(date -u -d '+30 minutes' +%Y-%m-%dT%H:%M:%SZ)"'"
      }'
```

The `date` call is GNU `date`. A `429` or `503` means the service is busy or a replica is still starting. Retry later, or schedule the run instead.

---

## Next Steps

- [HTTP API](../guides/http-api.md): every route, field, status and error code.
- [Available Models and Pipelines](../available-models.md): what is in the catalog, and how to send one tile straight to a model.
- [Adding a Model](../guides/adding-models.md) and [Adding a Pipeline](../guides/adding-pipelines.md): put your own into the catalog.
- [Request Lifecycle](../architecture/request-lifecycle.md): what happens between the request and the file.
