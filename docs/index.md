# Model Service Documentation

## Overview

Model Service is a Helm based deployment framework for serving pathology models and whole-slide pipelines on Kubernetes with Ray Serve.

Problem solved:
turn trained weights into stable HTTP endpoints and whole-slide jobs without serving code of your own. A model is one YAML file. A pipeline is one YAML file that turns a slide into one output file, such as a heatmap or a table of embeddings.

Use this documentation when:

- you want to run a model or a pipeline that is already deployed,
- you want to add a model, a pipeline or a component,
- or you deploy and operate the service.

## What You Get

- Catalog files in `catalog/models/` and `catalog/pipelines/`, one YAML file per model and pipeline. The loader checks every file before it runs and reports each mistake with the file, the YAML path and a fix.
- Components in `src/components/`: the loaders, runtimes, transforms, splits and gathers that catalog files name with `use:`. You write Python only when one is missing.
- A control plane: an HTTP API that lists what is deployed, runs a pipeline while you wait, or schedules it as a durable execution with retries, a deadline and cancellation.
- A model host: every model runs on the same Ray Serve deployment class, with batching and autoscaling set in its file.
- A pipeline runner: one Ray Serve application that executes every pipeline. It reads the slide, cuts tiles, calls the models and writes the output file.
- EMPAIA apps: the control plane registers a pipeline that has a `providers.empaia` section as an EMPAIA app and runs its jobs.

## Two Ways to Use the Service

Depending on your goal, you will either run what is deployed or add something new:

1. **Run an existing model or pipeline**
   If what you need is already in [Available Models and Pipelines](available-models.md), you only need the service's URL.
   _Action:_ Go to [Quick Start](get-started/quick-start.md).

2. **Add a new model or pipeline**
   If you're bringing trained weights, follow [Adding a Model](guides/adding-models.md) and [Adding a Pipeline](guides/adding-pipelines.md). This takes YAML, not Python, and deploys with a chart upgrade.

## Start Here

### I want to run a model or pipeline that is deployed

1. [Quick Start](get-started/quick-start.md)
2. [Available Models and Pipelines](available-models.md)
3. [HTTP API](guides/http-api.md)

### I want to add a model or a pipeline

1. [Development Setup](guides/development.md)
2. [Adding a Model](guides/adding-models.md)
3. [Adding a Pipeline](guides/adding-pipelines.md)
4. [Writing a Component](guides/writing-components.md) (only if a piece you need is missing from the [Components](reference/components.md) reference)

### I want to deploy and operate the service

1. [Deployment Guide](guides/deployment-guide.md)
2. [Configuration Reference](guides/configuration-reference.md)
3. [Troubleshooting](guides/troubleshooting.md)

### I want to offer a pipeline in EMPAIA

1. [Adding a Pipeline](guides/adding-pipelines.md#offer-it-in-empaia) (the `providers.empaia` keys)
2. [EMPAIA Integration](architecture/empaia.md)

## Documentation Map

### Getting Started

- [Quick Start](get-started/quick-start.md): list what is deployed, run a pipeline, read the output.

### Guides

- [Deployment Guide](guides/deployment-guide.md): build the images, install the chart, upgrade.
- [Adding a Model](guides/adding-models.md): one file in `catalog/models/`.
- [Adding a Pipeline](guides/adding-pipelines.md): one file in `catalog/pipelines/` that runs a model over a slide.
- [Writing a Component](guides/writing-components.md): a loader, runtime, transform, split, gather or data format as one class.
- [Configuration Reference](guides/configuration-reference.md): every setting and where it lives.
- [HTTP API](guides/http-api.md): every route, body and error code.
- [Development Setup](guides/development.md): install, and the commands that check your change.
- [Troubleshooting](guides/troubleshooting.md): from symptom to cause to fix.

### Models

- [Available Models and Pipelines](available-models.md): what the catalog holds, and how to send one tile straight to a model.

### Architecture

- [Overview](architecture/overview.md): the processes, what each owns, and how a catalog file reaches them.
- [Request Lifecycle](architecture/request-lifecycle.md): one run from the HTTP call to the output file.
- [Queues and Backpressure](architecture/queues-and-backpressure.md): where a request waits or is refused, and the setting for each.
- [EMPAIA Integration](architecture/empaia.md): how a pipeline becomes an app and how a job flows.
- [ADR 0001](adr/0001-run-scheduler-outside-ray-serve.md): why the scheduler runs outside Ray Serve.

### Reference

`tools/generate.py` writes these pages from the code and `catalog/`. Don't edit them by hand.

- [Components](reference/components.md): every component with its options, where a file may name it, and what it takes and gives.
- [Models](reference/models.md): every model file in the catalog.
- [Pipelines](reference/pipelines.md): every pipeline file with its inputs, output and parameters.
- [Data Formats](reference/formats.md): the files pipelines write, by media type and version.

## Important Notes

- Run `uv run pytest tests/catalog` after every change to a catalog file. The control plane runs the same load on what is deployed.
- A catalog change deploys with a chart upgrade. A component change is code and needs new images.
- The repository keeps dated deployment and validation records in `docs/operations/`. They describe the system on their date and are not part of this site.

## Glossary

- Catalog: the folder `catalog/` with one YAML file per model and per pipeline.
- Model: a catalog file naming weights, a runtime, transforms, and what goes in and out.
- Pipeline: a catalog file whose steps turn a slide into one output file.
- Component: a class in `src/components/` that a catalog file names with `use:`.
- Control plane: the FastAPI service outside Ray that serves the HTTP API, holds the scheduler and loads the catalog.
- Pipeline runner: the Ray Serve application that executes pipelines.
- Execution: a scheduled run stored in PostgreSQL.

The full list is in the [Glossary](glossary.md).

## Related Links

- [GitHub repository](https://github.com/RationAI/model-service)
- [KubeRay installation guide](https://docs.ray.io/en/latest/cluster/kubernetes/getting-started/kuberay-operator-installation.html)
- [Ray Serve on Kubernetes](https://docs.ray.io/en/latest/serve/production-guide/kubernetes.html)
