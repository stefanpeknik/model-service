# Model Service Documentation

Model Service runs pathology models and whole-slide pipelines on Ray Serve
and Kubernetes, without serving code of your own. A model is one YAML file. A
pipeline is one YAML file that turns a slide into one output file, such as a
heatmap or a table of embeddings. The service checks the files, deploys them,
batches and scales the models, and runs pipelines as durable jobs.

## What is in it

- **Catalog files.** `catalog/models/` and `catalog/pipelines/` hold one YAML
  file per model and pipeline. The loader checks every file before it runs
  and reports each mistake with the file, the YAML path and a fix.
- **Components.** The loaders, runtimes, transforms, splits and gathers that
  catalog files name with `use:`, in `src/components/`. You write Python only
  when one is missing.
- **A control plane.** An HTTP API that lists what is deployed, runs a
  pipeline while you wait, or schedules it as a durable execution with
  retries, a deadline and cancellation.
- **A model host.** Every model runs on the same Ray Serve deployment class,
  with batching and autoscaling set in its file.
- **A pipeline runner.** One Ray Serve application that executes every
  pipeline. It reads the slide, cuts tiles, calls the models and writes the
  output file.
- **EMPAIA apps.** The control plane registers a pipeline that has a
  `providers.empaia` section as an EMPAIA app and runs its jobs.

## Start here

### I want to run a model or pipeline that is deployed

You have the service's URL.

1. [Quick Start](get-started/quick-start.md): list what is deployed, run a
   pipeline, read the output.
2. [Available Models and Pipelines](available-models.md): what the catalog
   holds, and how to send one tile straight to a model.
3. [HTTP API](guides/http-api.md): every route, body and error code.

### I want to add a model or a pipeline

You have a checkout and trained weights. This takes YAML, not Python.

1. [Development setup](guides/development.md): install, and the commands
   that check your change.
2. [Adding a model](guides/adding-models.md): one file in `catalog/models/`.
3. [Adding a pipeline](guides/adding-pipelines.md): one file in
   `catalog/pipelines/` that runs the model over a slide.
4. [Writing a component](guides/writing-components.md): only if a loader,
   runtime, transform, split, gather or data format you need is missing from
   the [Components](reference/components.md) reference.

### I deploy and operate it

1. [Deployment Guide](guides/deployment-guide.md): build the images, install
   the chart, upgrade.
2. [Configuration Reference](guides/configuration-reference.md): every
   setting and where it lives.
3. [Troubleshooting](guides/troubleshooting.md): from symptom to cause to
   fix.

### I offer a pipeline in EMPAIA

1. [Adding a pipeline](guides/adding-pipelines.md#offer-it-in-empaia): the
   `providers.empaia` keys.
2. [EMPAIA Integration](architecture/empaia.md): how a pipeline becomes an
   app and how a job flows.

### I want to know how it is built

1. [Architecture Overview](architecture/overview.md): the processes, what
   each owns, and how a catalog file reaches them.
2. [Request Lifecycle](architecture/request-lifecycle.md): one run from the
   HTTP call to the output file.
3. [Queues and Backpressure](architecture/queues-and-backpressure.md): where
   a request waits or is refused, and the setting for each.
4. [ADR 0001](adr/0001-run-scheduler-outside-ray-serve.md): why the scheduler
   runs outside Ray Serve.

## Reference

`tools/generate.py` writes these pages from the code and `catalog/`. Don't
edit them by hand.

- [Components](reference/components.md): every component with its options,
  where a file may name it, and what it takes and gives.
- [Models](reference/models.md): every model file in the catalog.
- [Pipelines](reference/pipelines.md): every pipeline file with its inputs,
  output and parameters.
- [Data Formats](reference/formats.md): the files pipelines write, by media
  type and version.

The [Glossary](glossary.md) defines the terms these pages use.

## Good to know

- Run `uv run pytest tests/catalog` after every change to a catalog file. The
  control plane runs the same load on what is deployed.
- A catalog change deploys with a chart upgrade. A component change is code
  and needs new images.
- The repository keeps dated deployment and validation records in
  `docs/operations/`. They describe the system on their date and are not part
  of this site.

## Related links

- [GitHub repository](https://github.com/RationAI/model-service)
- [KubeRay installation guide](https://docs.ray.io/en/latest/cluster/kubernetes/getting-started/kuberay-operator-installation.html)
- [Ray Serve on Kubernetes](https://docs.ray.io/en/latest/serve/production-guide/kubernetes.html)
