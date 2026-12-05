# Model Service Documentation

## Overview

Model Service runs pathology models and whole-slide pipelines on Ray Serve
and Kubernetes.

Problem solved: serving a trained model, or running it over a whole slide,
without writing serving code. A model is one YAML file. A pipeline is one
YAML file that turns a slide into one output file, such as a heatmap or a
table of embeddings. The service checks the files, deploys them, batches and
scales the models, and runs pipelines as durable jobs.

Use this documentation when:

- you want results from a model or pipeline that is already deployed,
- you have trained weights and want to serve them or run them over slides,
- you deploy and operate the service,
- or you offer a pipeline as an EMPAIA app.

## What You Get

- **Catalog files.** `catalog/models/` and `catalog/pipelines/` hold one YAML
  file per model and pipeline. Every file is checked before it runs, and
  each mistake is reported with the file, the YAML path and a fix.
- **Components.** The loaders, runtimes, transforms, splits and gathers that
  catalog files name with `use:`, in `src/components/`. New code is needed
  only when one is missing.
- **A control plane.** An HTTP API that lists what is deployed, runs a
  pipeline while you wait, or schedules it as a durable execution with
  retries, deadlines and cancellation.
- **A generic model host.** Every model runs on the same Ray Serve
  deployment, with batching and autoscaling set in its file.
- **A pipeline runner.** One Ray Serve application that executes every
  pipeline: it reads the slide, cuts tiles, calls the models and writes the
  output file.
- **EMPAIA apps.** A pipeline with a `providers.empaia` section is registered
  as an EMPAIA app and runs EMPAIA jobs.
- **A generated reference.** Every component, model, pipeline and data
  format, written from the code and the catalog.

## Start Here

### I want to run an existing model or pipeline

The service is deployed and you have its URL.

1. [Quick Start](get-started/quick-start.md): list what is deployed, run a
   pipeline, read the output.
2. [Available Models and Pipelines](available-models.md): what the catalog
   holds, and how to send one tile straight to a model.
3. [HTTP API](guides/http-api.md): every route, body and error code.

### I want to add a model or a pipeline

You have a checkout and trained weights. This needs YAML, not Python.

1. [Development Setup](guides/development.md): install, and the commands
   that check your change.
2. [Adding a Model](guides/adding-models.md): one file in `catalog/models/`.
3. [Adding a Pipeline](guides/adding-pipelines.md): one file in
   `catalog/pipelines/` that runs the model over a slide.
4. [Writing a Component](guides/writing-components.md): only if a loader,
   runtime, transform, split, gather or data format you need does not exist
   yet. Check the [Components](reference/components.md) reference first.

### I deploy and operate it

1. [Deployment Guide](guides/deployment-guide.md): build the images, install
   the chart, upgrade safely.
2. [Configuration Reference](guides/configuration-reference.md): every
   setting and where it lives.
3. [Troubleshooting](guides/troubleshooting.md): from symptom to cause to
   fix.

### I integrate with EMPAIA

1. [Adding a Pipeline](guides/adding-pipelines.md), section "Offer it in
   EMPAIA": the `providers.empaia` keys.
2. [EMPAIA Integration](architecture/empaia.md): how a pipeline becomes an
   app and how a job flows.

## Documentation Map

### Get Started

- [Quick Start](get-started/quick-start.md): first result from a deployed
  service, with `curl`.
- [Available Models and Pipelines](available-models.md): what the catalog
  holds, and raw inference on one tile.
- [HTTP API](guides/http-api.md): the control plane's routes, bodies,
  statuses and error codes.

### Guides

- [Development Setup](guides/development.md): install, test, lint,
  regenerate, repository layout.
- [Adding a Model](guides/adding-models.md): the model file, key by key.
- [Adding a Pipeline](guides/adding-pipelines.md): steps, parameters, the
  output, and the EMPAIA section.
- [Writing a Component](guides/writing-components.md): a new component or
  data format in Python, and its test.
- [Deployment Guide](guides/deployment-guide.md): images, the Helm chart,
  rollouts.
- [Configuration Reference](guides/configuration-reference.md): chart
  values, environment variables and per-model settings.
- [Troubleshooting](guides/troubleshooting.md): diagnostics for catalog,
  deployment and runtime failures.

### Architecture

- [Overview](architecture/overview.md): the processes, what each owns, and
  how a catalog file becomes a running thing.
- [Request Lifecycle](architecture/request-lifecycle.md): one run from the
  HTTP call to the output file.
- [Queues and Backpressure](architecture/queues-and-backpressure.md):
  batching, queues and capacity limits, and the setting for each.
- [EMPAIA Integration](architecture/empaia.md): apps, registration and job
  flow.
- [ADR 0001](adr/0001-run-scheduler-outside-ray-serve.md): why the scheduler
  runs outside Ray Serve.

### Reference

Generated by `tools/generate.py` from the code and `catalog/`. Do not edit
these pages by hand.

- [Components](reference/components.md): every component, where it may be
  used, its options, what it takes and gives.
- [Models](reference/models.md): every model file in the catalog.
- [Pipelines](reference/pipelines.md): every pipeline file, with its inputs,
  output and parameters.
- [Data Formats](reference/formats.md): the files pipelines write, by media
  type and version.

### Glossary

- [Glossary](glossary.md): the terms these pages use, with the names the
  code uses.

## Important Notes

- Run `uv run pytest tests/catalog` after every change to a catalog file. It
  is the same check the control plane runs on what is deployed.
- A catalog change deploys with a chart upgrade. A component change is code
  and needs new images.
- The repository also keeps dated deployment and validation records in
  `docs/operations/`. They describe the system as it was on their date and
  are not part of this site.

## Related Links

- [GitHub repository](https://github.com/RationAI/model-service)
- [KubeRay installation guide](https://docs.ray.io/en/latest/cluster/kubernetes/getting-started/kuberay-operator-installation.html)
- [Ray Serve on Kubernetes](https://docs.ray.io/en/latest/serve/production-guide/kubernetes.html)
