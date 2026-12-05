# Glossary

The terms these pages use, spelled as the code and the catalog files spell
them.

## Catalog

| Term | Meaning |
| --- | --- |
| binding | `{parameter: <name>}` written as an option's value. The option then takes the parameter's value. |
| catalog | The folder `catalog/` with `models/<id>.yaml` and `pipelines/<id>.yaml`. The file name is the ID. |
| component | A class in `src/components/` that a catalog file names with `use: <name>`, with options as the other keys. Listed in [Components](reference/components.md). |
| digest | A SHA-256 of what decides a model's outputs: `loader`, `runtime`, `pre`, `post`, `input`, `output` and `batching.max_size`. A resolved document has a digest too. |
| environment | One deployment target. Its folder `deploy/helm/environments/<environment>/` holds Helm values and patches. |
| kind | What a component is, which decides where a file may name it: loader, runtime, transform, split, gather, converter or publisher. |
| model | A file in `catalog/models/`: weights, a runtime, transforms, and what goes in and out. See [Adding a model](guides/adding-models.md). |
| output | The one named file a pipeline writes, the value after its last step. |
| parameter | An entry of a pipeline's `parameters` with a `default`. A caller may set it per run. |
| patch | A file `<environment>/models/<id>.yaml` or `<environment>/pipelines/<id>.yaml` holding only the keys that differ in that environment. The loader deep-merges it over the base file. |
| pipeline | A file in `catalog/pipelines/`: steps that turn a slide into one output file. See [Adding a pipeline](guides/adding-pipelines.md). |
| resolved document | A pipeline with every option and parameter value written out. The control plane stores it when it admits a run and sends it to the pipeline runner. |
| slot | A key of a catalog file that takes components of one kind: `loader`, `runtime`, `pre`, `post`, `steps`, and the `inputs` and `outputs` of `providers.empaia`. |
| step | An entry of a pipeline's `steps`. A component step is `{use: <name>, …}`, a model step is `{model: <id>}`. |

## Data

| Term | Meaning |
| --- | --- |
| data format | A named, versioned file layout a value type is written in: `score_grid`, `embedding_table`, `regions`, `value`. See [Data formats](reference/formats.md). |
| gather | A component that collects many items into one: `stitch`, `stack`. |
| grid | How a split cut a slide level into tiles: tile size and stride. A gather uses it to put the results back. |
| item | One element of a value, such as one tile, with its key, its data and its placement. |
| item transform | A transform that needs the items' placements, the validity band or the run's inputs. Only a pipeline's `steps` can name it. |
| placement | Where an item's data sits on a slide level: position, size and the level's scale. |
| split | A component that turns one item into many: `tiles`. |
| transform | A component that maps each item to one item. One that works on bare arrays also fits a model's `pre` and `post`. |
| validity band | Where on the slide an item's data means anything. Mask steps such as `tissue_otsu` and `roi` narrow it, and `tiles` skips what lies outside. |
| value | What flows from step to step. A step declares the value it takes and the value it gives: value type, dtype, shape, resolution, and whether it is one item or many. |
| value type | The name of what a value is: `slide`, `image`, `scores`, `embedding`, `table`, `value`, `regions`. |

## Running

| Term | Meaning |
| --- | --- |
| attempt | One try at running an execution. A retryable failure or an expired lease leads to another, up to a limit. |
| capacity slot | The right to use one model for one scheduled run. A model has `serving.max_concurrent_runs` slots, or the control plane's `PER_MODEL_LIMIT` when the file leaves it out, and an attempt starts only when every model it calls has one free. |
| control plane | The FastAPI service outside Ray that serves the HTTP API, holds the scheduler and loads the catalog. |
| data plane | The Ray Serve side that does the computing: the model hosts and the pipeline runner. |
| execution | A scheduled run stored in PostgreSQL. Its status is `queued`, `running`, `succeeded`, `failed` or `cancelled`. |
| input access | The part of a run request that says how the runner reaches its inputs, for example a root folder on shared storage. |
| lease | A control plane's time-limited claim on an execution's work. It renews the lease while working, and an expired lease lets another replica take over. |
| model host | The one Ray Serve deployment class that serves every model file. Each model is its own Serve application at `/<model-id>`. |
| pipeline runner | The Serve application `pipeline-runner` that executes pipelines: it reads the slide, calls the models and writes the output. |
| provider | Where a run's inputs come from and its output goes. `shared_storage` serves the HTTP API's callers, and the EMPAIA provider serves EMPAIA jobs. |
| raw inference | One tile sent straight to a model with `POST /<model-id>/` on Ray Serve, without a pipeline or the control plane. |
| shared storage | A file system mounted in the cluster that callers and the pipeline runner both reach. Slides are read from it and outputs written to it. |
| synchronous run | `POST /v1/pipelines/<id>/run`. The call waits for the result and stores nothing, in contrast to `/schedule`, which creates an execution. |

## EMPAIA

| Term | Meaning |
| --- | --- |
| app | What a pipeline with a `providers.empaia` block becomes in EMPAIA. |
| App Service | The EMPAIA API a job reads its inputs from and writes its results to. |
| converter | A component that turns an EMPAIA input, such as a `wsi` or a drawn `polygon`, into the file a pipeline reads. |
| EAD | EMPAIA App Description: the document that declares an app's inputs, outputs and modes. The service generates it from the pipeline file. |
| JES | Job Execution Service: the EMPAIA service that posts jobs to `POST /v1/empaia/pipelines/<id>`. |
| mode | How an app's jobs start. `standalone` is started by a user, `preprocessing` by EMPAIA for new slides. |
| publisher | A component that sends a pipeline's output file to EMPAIA as an EAD type, such as `continuous_pixelmap`. |
| trigger | A tissue and stain tag pair. EMPAIA preprocesses slides that carry it with the app. |

How these fit together is in [EMPAIA integration](architecture/empaia.md).

## Ray

| Term | Meaning |
| --- | --- |
| deployment | In Ray Serve, a scalable unit of code inside a Serve application. Not the same as a Kubernetes Deployment. |
| RayService | The KubeRay custom resource that manages a Ray cluster and its Serve applications. |
| replica | One running instance of a deployment. A model's replica holds its weights in memory. |
| Serve application | A unit Ray Serve deploys under one route. Each model is one, and so is the pipeline runner. |
| worker group | A pool of Ray worker pods with one resource profile, such as the GPU workers. |
