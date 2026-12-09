# Glossary

## Catalog

- **binding**: `{parameter: <name>}` as an option's value, which then takes the parameter's value.
- **catalog**: `catalog/models/<id>.yaml` and `catalog/pipelines/<id>.yaml`. The file name is the ID.
- **component**: A class in `src/components/` that a catalog file names with `use: <name>`. Listed in [Components](reference/components.md).
- **digest**: SHA-256 of what decides a model's outputs: `loader`, `runtime`, `pre`, `post`, `input`, `output` and `batching.max_size`. A resolved document has one too.
- **environment**: One deployment target, with Helm values and patches in `deploy/helm/environments/<environment>/`.
- **kind**: Loader, runtime, transform, split, gather, converter or publisher. It decides where a file may name a component.
- **model**: A file in `catalog/models/`. See [Adding New Models](guides/adding-models.md).
- **output**: The one file a pipeline writes, the value after its last step.
- **parameter**: An entry of a pipeline's `parameters`, with a `default`, that a caller may set per run.
- **patch**: `<environment>/models/<id>.yaml` or `<environment>/pipelines/<id>.yaml`: only the keys that differ there, deep-merged over the base file.
- **pipeline**: A file in `catalog/pipelines/`. See [Adding New Pipelines](guides/adding-pipelines.md).
- **resolved document**: A pipeline with every option and parameter value written out. The control plane stores it and sends it to the pipeline runner.
- **slot**: A key that takes components of one kind: `loader`, `runtime`, `pre`, `post`, `steps`, and the `inputs` and `outputs` of `providers.empaia`.
- **step**: An entry of a pipeline's `steps`: `{use: <name>, …}` or `{model: <id>}`.

## Data

- **data format**: A versioned file layout: `score_grid`, `embedding_table`, `regions`, `value`. See [Data Formats](reference/formats.md).
- **gather**: Collects many items into one: `stitch`, `stack`.
- **grid**: Tile size and stride of a split. A gather uses it to put the results back.
- **item**: One element of a value, such as a tile, with key, data and placement.
- **item transform**: A transform that needs placements, the validity band or the run's inputs, so only `steps` can name it.
- **placement**: An item's position, size and level scale on the slide.
- **split**: Turns one item into many: `tiles`.
- **transform**: Maps each item to one item. One that works on bare arrays also fits `pre` and `post`.
- **validity band**: Where on the slide data is meaningful. Mask steps (`tissue_otsu`, `roi`, `mask_input`, `score_threshold`) narrow it, and `tiles` skips the rest.
- **value**: What flows from step to step: value type, dtype, shape, resolution, and whether it is one item or many.
- **value type**: `slide`, `image`, `scores`, `embedding`, `table`, `value` or `regions`.

## Running

- **attempt**: One try at an execution. A retryable failure or an expired lease leads to another, up to a limit.
- **capacity slot**: One scheduled run's right to use one model. A model has `serving.max_concurrent_runs` slots, or `PER_MODEL_LIMIT` when the file leaves it out.
- **control plane**: The FastAPI service outside Ray: HTTP API, scheduler, catalog loader.
- **data plane**: The Ray Serve side: the model hosts and the pipeline runner.
- **execution**: A scheduled run stored in PostgreSQL. Status: `queued`, `running`, `succeeded`, `failed` or `cancelled`.
- **input access**: How the runner reaches a run's inputs, such as a root folder on shared storage.
- **lease**: A control plane's time-limited claim on an execution. When it expires, another replica takes over.
- **model host**: The Ray Serve deployment class behind every model, one Serve application each at `/<model-id>`.
- **pipeline runner**: The Serve application `pipeline-runner` that executes pipelines.
- **provider**: Where a run's inputs come from and its output goes: `shared_storage` for HTTP callers, the EMPAIA provider for EMPAIA jobs.
- **raw inference**: One tile sent straight to a model with `POST /<model-id>/` on Ray Serve.
- **shared storage**: A file system that callers and the pipeline runner both reach.
- **synchronous run**: `POST /v1/pipelines/<id>/run`. It waits for the result and stores nothing.

## EMPAIA

How these fit together is in [EMPAIA Integration](architecture/empaia.md).

- **app**: What a pipeline with a `providers.empaia` block becomes in EMPAIA.
- **App Service**: The EMPAIA API a job reads inputs from and writes results to.
- **converter**: Turns an EMPAIA input, such as a `wsi` or a `polygon`, into the file a pipeline reads.
- **EAD**: EMPAIA App Description: an app's inputs, outputs and modes, generated from the pipeline file.
- **JES**: Job Execution Service. It posts jobs to `POST /v1/empaia/pipelines/<id>`.
- **mode**: How an app's jobs start: `standalone` by a user, `preprocessing` by EMPAIA for new slides.
- **publisher**: Sends a pipeline's output file to EMPAIA as an EAD type, such as `continuous_pixelmap`.
- **trigger**: A tissue and stain tag pair. EMPAIA preprocesses slides that carry it with the app.

## Ray

- **deployment**: A scalable unit inside a Serve application. Not a Kubernetes Deployment.
- **RayService**: The KubeRay resource that manages a Ray cluster and its Serve applications.
- **replica**: One running instance of a deployment. A model's replica holds its weights in memory.
- **Serve application**: What Ray Serve deploys under one route: each model, and the pipeline runner.
- **worker group**: Ray worker pods with one resource profile.
