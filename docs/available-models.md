# Available Models and Pipelines

What the catalog holds today, and how to send a single tile straight to a model. The generated reference has every detail: [Models](reference/models.md) and [Pipelines](reference/pipelines.md).

The catalog is the set of files in `catalog/`. Which of them a deployment runs is that environment's choice, through the chart values `models` and `pipelines`. To see what an instance runs, ask it:

```bash
curl "$API/v1/models"
curl "$API/v1/pipelines"
```

## Overview of Endpoints

Every deployed model has its own route on Ray Serve for [raw inference](#raw-inference) on one tile. Whole slides go through a [pipeline](#pipelines) on the control plane.

| Model | Route Prefix | Model Type |
| --- | --- | --- |
| [`prostate-classifier-1`](reference/models.md#prostate-classifier-1) | `/prostate-classifier-1` | Binary Classification |
| [`episeg-1`](reference/models.md#episeg-1) | `/episeg-1` | Semantic Segmentation |
| [`virchow2`](reference/models.md#virchow2) | `/virchow2` | Foundation Model / Embeddings |
| [`prov-gigapath`](reference/models.md#prov-gigapath) | `/prov-gigapath` | Foundation Model / Embeddings |

---

## Model Specifications

Every model takes `uint8` tiles with the channels first, `(3, height, width)`, and returns `float32`. Normalisation and resizing are part of the model file, so a caller sends plain pixels.

### 1. Prostate Classifier (`/prostate-classifier-1`)

- **Input**: RGB tile, 512 × 512 px at 0.468 µm/px.
- **Output**: One cancer score in 0..1.

### 2. Episeg (`/episeg-1`)

- **Input**: RGB tile, 1024 × 1024 px at 0.468 µm/px.
- **Output**: A 1024 × 1024 map of epithelium scores in 0..1.

### 3. Virchow2 (`/virchow2`)

- **Input**: RGB tile, 224 × 224 px at 0.5 µm/px.
- **Output**: Two embedding vectors of 1280 numbers, `global` and `local_mean`.

### 4. Prov-GigaPath (`/prov-gigapath`)

- **Input**: RGB tile, 256 × 256 px at 0.5 µm/px.
- **Output**: One embedding vector of 1536 numbers, `tile`.

---

## Pipelines

| Pipeline | Calls | Writes |
| --- | --- | --- |
| [`prostate-heatmap`](reference/pipelines.md#prostate-heatmap) | `prostate-classifier-1` | `heatmap`, a [`score_grid`](reference/formats.md#score_grid) (`.npz`) |
| [`prostate-heatmap-mask`](reference/pipelines.md#prostate-heatmap-mask) | `prostate-classifier-1` | `heatmap`, a `score_grid`. Takes the tissue mask as a second input file instead of detecting tissue. |
| [`episeg-heatmap`](reference/pipelines.md#episeg-heatmap) | `episeg-1` | `heatmap`, a `score_grid` with one score per pixel |
| [`virchow2-embeddings`](reference/pipelines.md#virchow2-embeddings) | `virchow2` | `embeddings`, an [`embedding_table`](reference/formats.md#embedding_table) (`.h5`) |
| [`prov-gigapath-embeddings`](reference/pipelines.md#prov-gigapath-embeddings) | `prov-gigapath` | `embeddings`, an `embedding_table` |

Each pipeline reads a `slide`, analyses the tiles that lie on tissue, and writes one file. All take an optional `region_of_interest` and the parameters `stride_fraction` and `min_valid_fraction`. `prostate-heatmap` is also offered as an [EMPAIA app](architecture/empaia.md).

Run them through the control plane, as the [Quick Start](get-started/quick-start.md) shows.

---

## Raw Inference

Each deployed model has its own route on Ray Serve, `POST /<model-id>/`. It takes one tile and returns the model's output for it. The request does not pass through the control plane. It goes to Ray Serve, which KubeRay exposes inside the cluster as the Service `<release>-serve-svc` on port 8000:

```bash
export SERVE=http://<release>-serve-svc.<namespace>.svc.cluster.local:8000
```

The contract is the same for every model.

- **Input**:
    - Body: one LZ4 frame holding the tile's bytes in the model's declared input type and shape, in C order. For an image that is `uint8`, channels first.
    - Header `x-input-shape`: that shape as comma-separated integers, for example `3,512,512`. It must equal the model's declared input shape, which `GET /v1/models/<model-id>` shows under `declaration.input.shape`.

- **Output**:
    - Body: `application/octet-stream`, one LZ4 frame holding the output's `float32` bytes in C order.
    - Header `x-output-shape`: the output's shape, for example `1,1,1`.

One request carries one tile. The replica groups concurrent requests into batches itself, see [Queues and Backpressure](architecture/queues-and-backpressure.md#5-batching-in-the-model-host-batching).

The example sends a black 512 × 512 tile to `prostate-classifier-1` with the `lz4` command-line tool, which reads and writes LZ4 frames. The tile is 3 × 512 × 512 = 786432 bytes.

```bash
head -c 786432 /dev/zero > tile.raw

lz4 -c tile.raw \
  | curl -sS -X POST "$SERVE/prostate-classifier-1/" \
      -H "x-input-shape: 3,512,512" \
      --data-binary @- \
      -D reply-headers.txt \
  | lz4 -d -c > score.raw

grep -i x-output-shape reply-headers.txt   # x-output-shape: 1,1,1
od -A n -t f4 score.raw                    # the score as a float
```

- **Errors**:
    - `400`: `x-input-shape` is missing or is not comma-separated integers.
    - `422`: `x-input-shape` differs from the declared shape, or the body is not one whole LZ4 frame of exactly that many bytes.

Both use the control plane's error envelope with the code `invalid_request`, see [HTTP API](guides/http-api.md#errors). When the model's queue (`serving.max_queued_requests`) is full, Ray Serve itself refuses the request with `503`, without that envelope.

A model that has scaled to zero starts a replica on the first request. That replica has to fetch the weights and may build a TensorRT engine, which can take minutes, so give the first call a long timeout.

The route trusts whatever reaches it on the cluster network. It has no authentication.

### What a Model Is Running

```bash
curl "$SERVE/prostate-classifier-1/describe"
```

```json
{
  "id": "prostate-classifier-1",
  "digest": "d79f2f99e5c0085e06b0cfcccc0d63a27ef323764ad030e1461420048f6ce001",
  "weights_revision": "<what the loader fetched>",
  "execution_providers": ["TensorrtExecutionProvider", "CUDAExecutionProvider", "CPUExecutionProvider"]
}
```

`digest` equals the one `GET /v1/models/<model-id>` reports when the replica runs the catalog's version of the model. `execution_providers` shows what the runtime runs on, so a fallback from the GPU to the CPU is visible. Like the raw route, this call starts a replica if none is running.

---

## When to Use a Pipeline Instead

Use raw inference when you already have tiles and want the model's numbers for each: a notebook, a test of new weights, a client that does its own tiling.

Use a pipeline when you have a slide. It finds the tissue, reads the tiles at the resolution the model needs, calls the model, puts the results back together and writes one file. It also checks that the model running is the one the catalog describes, and a scheduled run retries after a failure. Start with the [Quick Start](get-started/quick-start.md). If no pipeline does what you need, [add one](guides/adding-pipelines.md).
