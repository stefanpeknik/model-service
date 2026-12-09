# Available Models & Endpoints

This document outlines the models currently running on the Model Service. It provides the necessary details for SDK developers and clients to construct valid requests, including the endpoints, expected input formats, and output formats.

A deployment picks what it runs with the chart values `models` and `pipelines`. The control plane lists what an instance runs with `GET /v1/models` and `GET /v1/pipelines`, see [HTTP API](guides/http-api.md).

## Overview of Endpoints

All model endpoints receive and return data over HTTP using `POST` requests. To minimize network overhead, image payloads and tensor outputs are compressed using **LZ4**.

| Application Name          | Route Prefix             | Model Type                    |
| ------------------------- | ------------------------ | ----------------------------- |
| **Prostate Classifier 1** | `/prostate-classifier-1` | Binary Classification         |
| **Episeg 1**              | `/episeg-1`              | Semantic Segmentation         |
| **Virchow2**              | `/virchow2`              | Foundation Model / Embeddings |
| **Prov-GigaPath**         | `/prov-gigapath`         | Foundation Model / Embeddings |

The routes are on Ray Serve, the Service `<release>-serve-svc` on port 8000. One request carries one tile; the replica batches concurrent requests itself. Whole slides go through a [pipeline](#5-pipelines) on the control plane.

### Request Format

Every model route takes the same request:

- **Input**: One LZ4 frame holding the tile's bytes in the model's declared input dtype and shape, in C order. An image is `uint8`, channels first, `(3, height, width)`.
- **Header** `x-input-shape` (required): That shape, for example `3,512,512`. It must equal `declaration.input.shape` from `GET /v1/models/<model-id>`.
- **Output**: One LZ4 frame holding the output's `float32` bytes in C order, with its shape in the `x-output-shape` header, for example `1,1,1`.

Normalisation and resizing are part of the model file, so a caller sends plain pixels.

This example sends a black 512 × 512 tile (3 × 512 × 512 = 786432 bytes) to `prostate-classifier-1` with the `lz4` command-line tool:

```bash
export SERVE=http://<release>-serve-svc.<namespace>.svc.cluster.local:8000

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

**Errors**: `400` when `x-input-shape` is missing or is not comma-separated integers, `422` when it differs from the declared shape or the body is not one whole LZ4 frame of exactly that many bytes. Both use the `invalid_request` code in the [error envelope](guides/http-api.md#errors). When the model's queue (`serving.max_queued_requests`) is full, Ray Serve refuses the request with `503`.

A model scaled to zero starts a replica on the first request, which can take minutes: give the first call a long timeout. The routes have no authentication.

`GET /<model-id>/describe` returns the model's `id`, `digest`, `weights_revision` and `execution_providers`, so you can see what a replica runs. It also starts a replica if none is running.

---

## Model Specifications

### 1. Binary Classifier (`/prostate-classifier-1`)

A binary classification model (e.g., tumor vs. normal tissue).

- **Input**: RGB tile, `uint8`, shape `(3, 512, 512)` at 0.468 µm/px.
- **Output**: A single floating-point number in 0..1 representing the classification score, shape `(1, 1, 1)`.

### 2. Semantic Segmentation (`/episeg-1`)

A semantic segmentation model yielding a prediction map over the input image.

- **Input**: RGB tile, `uint8`, shape `(3, 1024, 1024)` at 0.468 µm/px.
- **Output**: An epithelium score in 0..1 per pixel, shape `(1, 1024, 1024)`.

### 3. Virchow2 (`/virchow2`)

A versatile foundation model (Virchow2) used primarily for generating embeddings or classification features.

- **Input**: RGB tile, `uint8`, shape `(3, 224, 224)` at 0.5 µm/px.
- **Output**: Two embedding vectors of 1280 numbers, `global` (the class token) and `local_mean` (the mean of the patch tokens), shape `(2, 1280)`.

### 4. Prov-GigaPath (`/prov-gigapath`)

A foundation model for pathology tile embeddings (Prov-GigaPath).

- **Input**: RGB tile, `uint8`, shape `(3, 256, 256)` at 0.5 µm/px.
- **Output**: One embedding vector of 1536 numbers, `tile`, shape `(1, 1536)`.

### 5. Pipelines

Pipelines run a model over a whole slide and write one file. They run through the control plane, not a Serve route: [HTTP API](guides/http-api.md) shows how to start one and read its output.

| Pipeline | Calls | Writes |
| --- | --- | --- |
| `prostate-heatmap` | `prostate-classifier-1` | `heatmap`, a [`score_grid`](reference/formats.md#score_grid) (`.npz`) |
| `prostate-heatmap-mask` | `prostate-classifier-1` | `heatmap`, a `score_grid`. Takes the tissue mask as an input file. |
| `episeg-heatmap` | `episeg-1` | `heatmap`, a `score_grid` with one score per pixel |
| `virchow2-embeddings` | `virchow2` | `embeddings`, an [`embedding_table`](reference/formats.md#embedding_table) (`.h5`) |
| `prov-gigapath-embeddings` | `prov-gigapath` | `embeddings`, an `embedding_table` |

Each pipeline reads a `slide`, analyses the tiles on tissue, and takes an optional `region_of_interest` and the parameters `stride_fraction` and `min_valid_fraction`. `prostate-heatmap` is also offered as an [EMPAIA app](architecture/empaia.md). [Models](reference/models.md) and [Pipelines](reference/pipelines.md) show every file in full.
