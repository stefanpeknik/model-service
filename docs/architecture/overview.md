# Architecture Overview

If you are new to the project, start here and then follow the links to the deeper pages. Terms are in the [Glossary](../glossary.md).

## Overview

Problem solved: run trained models and whole-slide pipelines that are YAML files in `catalog/`, built from components in `src/components/`, without serving code per model.

## System Architecture

Model Service is built on Kubernetes + KubeRay + Ray Serve, with a FastAPI control plane and PostgreSQL beside them:

```mermaid
flowchart TB
    caller["Callers: HTTP clients, EMPAIA Job Execution Service"]
    raw["Callers sending single tiles"]

    subgraph cp["Control plane (FastAPI, outside Ray)"]
        api["/v1/models, /v1/pipelines, /v1/executions, /v1/empaia"]
        sched["Execution scheduler"]
        cat["Catalog, read from a mounted ConfigMap"]
    end
    db[("PostgreSQL")]

    subgraph ray["Data plane: Ray Serve (one RayService)"]
        runner["pipeline-runner application, /pipelines"]
        models["One application per model, /model-id"]
    end

    caller -->|HTTP| api
    api --> sched
    sched <--> db
    sched -->|"POST /pipelines/"| runner
    runner -->|"Ray handle: infer, describe"| models
    raw -->|"POST /model-id/"| models
```

- The **control plane** is a FastAPI service outside Ray. It serves the public API, holds the catalog, and schedules durable runs in PostgreSQL.
- The **data plane** is Ray Serve. One application, `pipeline-runner`, executes every pipeline. Each model is its own application at `/<model-id>`, all running the same model host.

## Core Concepts & Hierarchy

Caller → Control Plane → Pipeline Runner → Model Application → Replica.

Raw inference on a single tile skips the control plane: the caller posts it to the model's Ray Serve route, see [Available Models and Pipelines](../available-models.md).

The main parts of the repository are:

1. **Catalog (`catalog/`)**: `models/<id>.yaml` and `pipelines/<id>.yaml`. See [Adding a Model](../guides/adding-models.md) and [Adding a Pipeline](../guides/adding-pipelines.md).
2. **Components (`src/components/`)**: the classes catalog files name with `use:`, plus the value types and their data formats. See [Writing a Component](../guides/writing-components.md).
3. **Service (`src/model_service/`)**: the plumbing that loads, checks and runs the two above.

### Processes and Packages

All paths are under `src/model_service/`.

| Package | Runs in | Owns |
| --- | --- | --- |
| `control_plane/` | control plane | The HTTP routes, synchronous runs, catalog reload, health routes. |
| `control_plane/scheduler/` | control plane | Durable executions in PostgreSQL: admission, leases, retries, deadlines, cancellation, capacity per model. |
| `model_host/` | one Serve application per model | Fetching weights, loading the runtime, batching, the input and output guards, `POST /<id>/` and `GET /<id>/describe`. |
| `pipeline_runner/` | the `pipeline-runner` Serve application | Running a resolved pipeline and writing the output file all-or-nothing. |
| `providers/` | both planes | Where run inputs come from and results go: `shared_storage/` and `empaia/`. |
| `catalog/` | every process | Loading, patching and checking catalog files. |
| `registry/` | every process | The scan that finds components. |
| `contracts/` | every process | The data shapes processes hand each other. |
| `http/` | control plane | Authentication and authorization hooks and the error envelope. |
| `composition/` | entry points | What uvicorn and Ray Serve import; the only modules that name the providers. |
| `reference/` | `tools/generate.py` | The generated JSON Schemas and `docs/reference/` pages. |

### Entry Points

- **Control plane**: `model_service.composition.control_plane:app` (uvicorn, port 8080).
- **Pipeline runner**: `model_service.composition.pipeline_runner:app`.
- **Every model**: `model_service.model_host.serve:app`.

## Catalog Loading

`load_catalog(root, environment)` turns the YAML files into a typed catalog or reports what is wrong.

1. **Read.** Every `models/*.yaml` and `pipelines/*.yaml` is parsed.
2. **Patch.** Each patch in `deploy/helm/environments/<environment>/` is deep-merged over its base file, by the rules in [Per-Environment Differences](../guides/adding-models.md#per-environment-differences).
3. **Resolve models.** Each `use:` is looked up in the registry for its slot, its options are validated, and `pre` and `post` are checked as a chain from `input` to `output`. Each model gets a digest.
4. **Resolve pipelines.** The chain check walks `steps` from the slide, parameters are bound to options, and the inputs are derived from the components.

One load lists every mistake, in the format [Development Setup](../guides/development.md#check-your-change) describes. When a patch set the offending key, the error names the patch file. `uv run pytest tests/catalog` and the control plane both run this load.

## Catalog Deployment

From the files that the values `models` and `pipelines` select, patched for the chosen `environment`, the Helm chart renders two things:

- **The Serve configuration.** One application per selected model at `/<id>`, with a `user_config` holding the model's ID, its patched document and the cache root. If any pipeline is selected, the chart adds the `pipeline-runner` application.
- **A ConfigMap** with one file, `catalog.json`, mounted into the control plane at `MODEL_CATALOG_DIR`.

The control plane checks the mounted directory every `CATALOG_RELOAD_SECONDS` (10 by default) and reloads in place when the files change. A catalog that fails to load is not swapped in: `GET /healthz/catalog` answers 503 with `reload_failed` until a later version loads.

A catalog change therefore needs a chart upgrade, with no image build and no control-plane restart. See the [Deployment Guide](../guides/deployment-guide.md).

The pipeline runner holds no catalog: each request carries the pipeline already resolved. A scheduled run stores that document on admission, so a later catalog change does not alter what it computes.

## Providers

A provider decides where a run's inputs come from and where its results go:

- **Shared storage** (`providers/shared_storage/`): the caller names files below an allowed root on a mounted volume, and the output is written there.
- **EMPAIA** (`providers/empaia/`): inputs are fetched from the App Service and results published to it. See [EMPAIA Integration](empaia.md).

Only the composition roots name providers. Adding one is a package under `providers/` with a `control_plane` module (scheduler adapter, optional routes and background work) and a `runner` module (input access), plus one line in each of `composition/control_plane.py`, `composition/pipeline_runner.py` and, for a catalog section, `composition/catalog.py`.

## Design Principles

1. **Declarative Configuration**: models and pipelines are YAML files, checked as a whole before anything runs.
2. **Components Stand Alone**: `components` imports nothing from `model_service`.
3. **Separation of Processes**: the control plane never imports Ray, and catalog loading imports no Ray, ONNX Runtime, torch or OpenSlide. `tests/test_process_boundaries.py` enforces it.
4. **Scheduler Outside Ray Serve**: admission, status reads, cancellation and deadlines keep working while Ray is down. See [ADR 0001](../adr/0001-run-scheduler-outside-ray-serve.md).

## Known Limits

- A deploy interrupts runs in flight. A scheduled run starts another attempt from the beginning. A synchronous caller has to call again.
- The runner compares each model's digest once, before the first stage. A model redeployed mid-run can answer some tiles with the old version and some with the new one.
- A model call has no timeout of its own. A stuck replica holds the run until its deadline passes.
- A model call that fails is tried three times. After that the whole run fails, and a retry starts again from the first tile.
- Delivery of scheduled runs is at least once.
- The pipeline runner and the model routes trust whatever reaches them on the cluster network. Only the control plane has authentication hooks, and by default they let every caller in.
- A transform cannot load weights of its own.

## Next Steps

- [Request Lifecycle](request-lifecycle.md)
- [Queues and Backpressure](queues-and-backpressure.md)
- [EMPAIA Integration](empaia.md)
- [Configuration Reference](../guides/configuration-reference.md)
