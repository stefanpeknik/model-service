# Architecture Overview

This section provides a structured overview of Model Service's architecture.

If you are new to the project, start here and then follow the links to the deeper pages. Terms are in the [Glossary](../glossary.md).

## Overview

Problem solved: run trained models and whole-slide pipelines that are YAML files in `catalog/`, built from components in `src/components/`, without serving code per model.

This page shows the processes that run them, what each owns, and how a catalog file becomes a running thing. The diagram below summarizes the control plane and the data plane.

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

There are two planes:

- The **control plane** is a FastAPI service outside Ray. It serves the public API, holds the catalog, and schedules durable runs in PostgreSQL.
- The **data plane** is Ray Serve. One application, `pipeline-runner`, executes every pipeline. Each model is its own application at `/<model-id>`, and all of them run the same generic model host.

## Core Concepts & Hierarchy

A pipeline run flows through several layers of the system:

Caller → Control Plane → Pipeline Runner → Model Application → Replica.

The control plane sends the run to the pipeline runner. The runner reads the slide, cuts tiles and calls the models through Ray handles. Raw inference on a single tile does not pass through the control plane. The caller posts it to the model's Ray Serve route, as [Available Models and Pipelines](../available-models.md) describes.

The main parts of the repository are:

1. **Catalog (`catalog/`)**: `models/<id>.yaml` and `pipelines/<id>.yaml`. The file name is the ID. Anyone adding a [model](../guides/adding-models.md) or a [pipeline](../guides/adding-pipelines.md) edits it.
2. **Components (`src/components/`)**: the classes catalog files name with `use:`: loaders, runtimes, transforms, splits, gathers, EMPAIA converters and publishers, plus the value types and their data formats. [Component authors](../guides/writing-components.md) edit it.
3. **Service (`src/model_service/`)**: the plumbing that loads, checks and runs the two above. Maintainers of the service edit it.

### Processes and Packages

All paths are under `src/model_service/`.

| Package | Runs in | Owns |
| --- | --- | --- |
| `control_plane/` | control plane | The HTTP routes (`routes/v1/`), synchronous runs, the mounted catalog and its reload, the health routes. |
| `control_plane/scheduler/` | control plane | Durable executions: admission, claims and leases, retries, deadlines, cancellation, capacity per model. PostgreSQL, with migrations applied at start. |
| `model_host/` | one Serve application per model | Fetching weights, loading the runtime, batching, the input and output guards, the raw-inference route `POST /<id>/` and `GET /<id>/describe`. |
| `pipeline_runner/` | the `pipeline-runner` Serve application | Running a resolved pipeline: stages cut at gathers, tiles in flight, progress, and an all-or-nothing write of the output file. |
| `providers/` | both planes | Where run inputs come from and results go: `shared_storage/` and `empaia/`. |
| `catalog/` | every process | Loading, patching and checking catalog files; the typed `Catalog`. |
| `registry/` | every process | The scan that finds components and enforces folder and name rules. |
| `contracts/` | every process | The data shapes processes hand each other: invocation, result, failure codes, the runner's HTTP format. |
| `http/` | control plane | Authentication and authorization hooks and the error envelope. |
| `composition/` | entry points | What uvicorn and Ray Serve import; the only modules that name the providers. |
| `reference/` | `tools/generate.py` | The generated JSON Schemas and `docs/reference/` pages. |

### Entry Points

- **Control plane**: `model_service.composition.control_plane:app` (uvicorn, port 8080).
- **Pipeline runner**: `model_service.composition.pipeline_runner:app`.
- **Every model**: `model_service.model_host.serve:app`.

## Catalog Loading

`load_catalog(root, environment)` turns the YAML files into a typed catalog or reports what is wrong.

1. **Read.** Every `models/*.yaml` and `pipelines/*.yaml` is parsed. A file name that is not a valid ID, invalid YAML and a repeated key are errors.
2. **Patch.** An environment is a folder, `deploy/helm/environments/<environment>/`, whose `models/<id>.yaml` and `pipelines/<id>.yaml` hold only what differs there. Each patch is deep-merged over its base file, by the rules in [Per-Environment Differences](../guides/adding-models.md#per-environment-differences).
3. **Resolve models.** Each `use:` is looked up in the registry for the slot it appears in, and its options are validated by the component's pydantic model. The `pre` and `post` transforms are checked as a chain from the declared `input` to the declared `output`. Each model gets a digest of what it computes.
4. **Resolve pipelines.** Models resolve first so pipelines can call them. The chain check walks `steps` with one value, which starts as the slide: each step must take what the step before gives, compared by value type, dtype, shape, resolution and one item or many. Parameters are bound to options, the pipeline's inputs are derived from its components, and the last step must give one item whose value type has a data format.

Every file is read and resolved before anything is reported, so one load lists every mistake, each in the format [Development Setup](../guides/development.md#check-your-change) describes. When a patch set the offending key, the error names the patch file.

`uv run pytest tests/catalog` runs this load for the base files and for every environment folder. The control plane runs the same load on what is deployed.

## Catalog Deployment

The Helm chart in `deploy/helm/` reads `catalog/` through a symlink, so there is one catalog. From the files that the values `models` and `pipelines` select, patched for the chosen `environment`, it renders two things:

- **The Serve configuration.** One application per selected model, each with the route `/<id>`, the same import path and a `user_config` holding the model's ID, its patched document and the cache root. The model host resolves that document with the catalog loader's own code, so the digest its `describe()` reports equals the catalog's. If any pipeline is selected, the chart adds the `pipeline-runner` application. A pipeline that calls a model the release does not deploy fails the render.
- **A ConfigMap** with one file, `catalog.json` (`{"models": {…}, "pipelines": {…}}`), mounted into the control plane as a directory at `MODEL_CATALOG_DIR`.

The control plane checks the mounted directory every `CATALOG_RELOAD_SECONDS` (10 by default) and reloads the catalog in place when the files change. A catalog that fails to load is not swapped in: the control plane keeps the one it has, and `GET /healthz/catalog` answers 503 with `reload_failed` and the error until a later version loads.

A catalog change therefore needs a chart upgrade, with no image build and no control-plane restart. A component change is code and needs new images. The [Deployment Guide](../guides/deployment-guide.md) has the commands.

The pipeline runner holds no catalog. Each request carries the pipeline already resolved, with parameter values filled in. A scheduled run stores that resolved document when it is admitted, and every attempt sends the stored one, so a later catalog change does not alter what the run computes.

## Providers

A provider decides where a run's inputs come from and where its results go. There are two:

- **Shared storage** (`providers/shared_storage/`): the caller names files below an allowed root on a mounted volume, and the output is written there. The public pipeline routes use it.
- **EMPAIA** (`providers/empaia/`): jobs arrive from EMPAIA's Job Execution Service; inputs are fetched from the App Service and results published to it. See [EMPAIA Integration](empaia.md).

A provider plugs in through two modules. Its `control_plane` module gives a `ControlPlaneContribution`: the scheduler adapter that admits and finishes its jobs, optional routes, and optional background work. Its `runner` module gives the pipeline runner input access for the access kinds it serves. A provider that offers pipelines through a key of its own under a pipeline's `providers:` also contributes that section to the catalog loader.

The control plane, the runner, the catalog and the scheduler name no provider. Only the composition roots do, so adding a provider is a package under `providers/` and one line in each of `composition/control_plane.py`, `composition/pipeline_runner.py` and, for a catalog section, `composition/catalog.py`.

## Design Principles

1. **Declarative Configuration**: models and pipelines are YAML files, checked as a whole before anything runs.
2. **Components Stand Alone**: `components` imports nothing from `model_service`, so a component can be written and tested without the service.
3. **Separation of Processes**: the control plane never imports Ray, and catalog loading imports no Ray, ONNX Runtime, torch or OpenSlide. `tests/test_process_boundaries.py` enforces which package may import which.
4. **Scheduler Outside Ray Serve**: admission, status reads, cancellation and deadline handling keep working while Ray or its GPU workers are down, as long as the control plane and PostgreSQL are reachable. The reasoning and the alternatives considered are in [ADR 0001](../adr/0001-run-scheduler-outside-ray-serve.md).

## Known Limits

- A deploy interrupts runs in flight. A scheduled run's lease expires and another attempt starts from the beginning. A synchronous caller gets an error and has to call again.
- The runner compares each model's digest with the pipeline document once, before the first stage. A model redeployed in the middle of a run can answer some tiles with the old version and some with the new one.
- A model call has no timeout of its own. The run's deadline is the only bound, so a stuck replica holds the run until the deadline passes.
- A model call that fails is tried three times. After that the whole run fails, and a retry of the run starts again from the first tile.
- Delivery of scheduled runs is at least once: after a lost control-plane replica, another attempt runs when the lease expires.
- The pipeline runner and the model routes trust whatever reaches them on the cluster network. Only the control plane has authentication hooks, and by default they let every caller in.
- A transform cannot load weights of its own. Only a model's loader fetches weights.

## Next Steps

- [Request Lifecycle](request-lifecycle.md): one run from the HTTP call to the output file.
- [Queues and Backpressure](queues-and-backpressure.md): where a request waits or is refused, and the setting for each.
- [EMPAIA Integration](empaia.md): how a pipeline becomes an EMPAIA app.
- [Configuration Reference](../guides/configuration-reference.md): every setting named on this page.
