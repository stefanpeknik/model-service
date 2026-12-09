# How model-service is put together

Model-service runs trained models (**models**) and whole-slide
**pipelines** on Ray Serve, the **data plane**. A **control plane** outside Ray
serves the public HTTP API, admits runs and can run pipelines durably.
Models and pipelines are YAML files in `catalog/` that name
**components**, small classes under `src/components/`. Those two folders are
what a newcomer writes; `src/model_service/` is the plumbing that loads,
checks and runs them. The [guides](../guides/add-a-model.md) show how to add each, and the
[reference](../reference/components.md) lists what exists.

```text
             callers: RationAI SDK, EMPAIA (via JES), notebooks
                                  │ HTTP                           │ raw tiles
┌─────────────────────────────────▼────────────────────────────┐   │
│ control plane (model_service/control_plane/, outside Ray)    │   │
│  /v1/models[/{m}]   (model catalog)                          │   │
│  /v1/pipelines   /v1/pipelines/{p}/run|schedule              │   │
│  /v1/executions/{id}[/cancel]   /v1/executions/lookup        │   │
│  /v1/empaia/pipelines/{p}  (JES HTTP execution backend)      │   │
│  catalog ◄── ConfigMap rendered from catalog/                │   │
│  execution scheduler (scheduler/) ◄──► PostgreSQL            │   │
└───────────────┬──────────────────────────────────────────────┘   │
      run call  │ POST /pipelines/                                 │ POST /{m}/
┌───────────────▼──────────────────────────────────────────────────▼─┐
│ data plane: Ray Serve (RayService)                                 │
│  pipeline-runner (pipeline_runner/serve.py), POST /pipelines/      │
│        │ Ray handle: infer(tile), describe()                       │
│  models (model_host/serve.py): prostate-classifier-1, …            │
└────────────────────────────────────────────────────────────────────┘
```

## Pieces

| Package | Owns |
| --- | --- |
| `deploy/helm/` (catalog wiring) | The chart reads the repo's `catalog/` through its `catalog` symlink (`helm template` and `helm package` follow it). Every `catalog/models/<id>.yaml` that the values' `models` selects (`["*"]` or named IDs) becomes one generic-host Serve application, with `deploy/helm/environments/<environment>/` patches deep-merged in and environment-wide settings from `modelSettings` (the cache root, the replicas' env vars and the applications' `runtime_env` setup timeout); `tests/deploy/test_chart.py` renders the chart and checks what it selects. `catalog/pipelines/` is selected the same way by `pipelines`; a pipeline calling a model the release doesn't deploy fails the render, and with any pipeline deployed the chart renders one `pipeline-runner` application sized by `pipelineRunner`. The pipeline runner requests a `cpuWorkerResource` Ray custom resource (`cpu_worker`) that only the CPU worker groups advertise in `rayStartParams`, so Ray never places it on a GPU worker's free CPUs; models don't request it. The catalog ConfigMap's `catalog.json` carries both folders; the prostate app is `prostate-heatmap`'s `providers.empaia`. |
| `src/model_service/control_plane/` | The control plane: public routes, synchronous runs, process wiring. The catalog ConfigMap is mounted whole at `MODEL_CATALOG_DIR`; `catalog_files.py` resolves its `catalog.json` through `load_catalog`, and `catalog_mount.py` reloads it when kubelet updates the files, keeping the old catalog when the new one fails and reporting why under `/healthz/catalog`. A catalog change no longer restarts the control plane. |
| `src/model_service/control_plane/http/` | The synchronous run and the scheduling calls shared by the API routes and provider routes. Auth, the error body and `ControlPlaneContribution` are in `src/model_service/http/`. |
| `src/model_service/contracts/` | Data shapes processes hand each other: invocation, result, failures, the pipeline runner's HTTP request and error envelope. |
| `src/model_service/control_plane/scheduler/` | Durable executions: admission, leases with fencing, retries, deadlines, cancellation, provider finish. PostgreSQL with Yoyo migrations. |
| `src/model_service/providers/` | Providers: shared storage and EMPAIA (AppService input and publication). Each exposes a `control_plane` and a `runner` module, which the composition roots (`src/model_service/composition/`) wire in; the control plane and the pipeline runner name none of them. `contracts/input_access.py` is the interface their input access implements. |
| `src/components/` | A top-level package beside `model_service`, holding what an author writes. `_kinds/` has the base class of each kind (loader, runtime, transform, split, gather, input converter, publisher; the transform kind's base is `ItemTransform`, and its subclass `Transform` works on bare arrays), `Options`, `Value` (what a component takes and gives: value type, dtype, shape, count, resolution), `Items` with its `Placement`, `Grid` and `Validity`, `RunContext` (the slide and the run's inputs), `Problem` and the slots, which authors import from `components` itself; it imports nothing from `model_service` at run time. The components sit in one folder per kind, which says where they may be used: `transforms/` (pipeline steps, and a model's `pre:`/`post:` for a `Transform`), `loaders/` and `runtimes/` (models), `splits/` and `gathers/` (pipelines), `providers/empaia/converters/` and `providers/empaia/publishers/` (EMPAIA provider settings). `_templates/` has one file per kind to copy (two for transforms); the scan skips it. The helpers for testing a component (`fake_slide`, `positional_slide`, `FakeHandle`, `run_component`, `FakeGateway`, the per-kind conformance suites and `offline.py`, the table of local weights that lets conformance run a loader or runtime by name) are test code in `tests/components/helpers/`, so images don't ship them. The pipeline components are the `tiles` split (ratiopath's grid and `slides/`'s `TileReader`), the `stitch` gather (ratiopath's `MaskBuilder`, tiles summed in key order so the map is the same on every run) and the `stack` gather (rows in key order), and the item transforms `read_level`, `tissue_otsu`, `mask_input`, `roi` and `score_threshold`. A pipeline's output is its final value, one item, which its value type writes in its format (`ValueType.writer`). Each item carries a `Validity` band (`_kinds/validity.py`): yes/no rasters with their placements on a slide level, and optional regions in level-0 pixels, which answers whether a tile passes (`passes`), layer by layer at each layer's own scale. A split gives every tile its parent's band, a model step and a transform keep it, and a gather's one item keeps the band of the item that was cut. |
| `src/model_service/registry/` | Finds and checks the components. Each kind's base class names its `folder` beside its `slots`, so the kind alone says where its components live and where catalog files may name them. `Registry.scan()` imports each kind's folder and fails when a component sits in another kind's folder (the error names the folder it belongs in) or two of one kind share a name; `default_registry()` is the scan of `components`, once per process. `providers/empaia/section/lookup.py` picks the converter or publisher of a declared EAD type. The rules sit here rather than in `components/` so that package holds only the pieces and what they subclass. |
| `src/model_service/catalog/` and `catalog/` | `load_catalog(root, environment)` deep-merges `deploy/helm/environments/<env>/` patches over the base files and resolves the models, then the pipelines, into a typed `Catalog` (`models` and `pipelines` by ID, each keeping its patched `declaration`), reporting every mistake as `<file>:<yaml path>: <what's wrong>. <what fits>. Hint: <fix>`. `tests/catalog/` loads the repo's `catalog/` for every environment. Model files (`catalog/models/`) resolve to a loader, a runtime, `pre`/`post` transforms and the `input`, `output`, `batching`, `resources` and `serving` blocks, with a digest of what the model computes; `input` declares the value type, dtype, shape and resolution, `output` the value type and shape (every output is float32), resolved to the value the model takes and gives (the output's resolution is the input's scaled by output size over input size), and `pre`/`post` are checked as a chain from it to `output`; a model names no other model, so a model taking embeddings resolves like any other and models load in any order. The digest covers loader, runtime, `pre`, `post`, `input`, `output` and `batching.max_size`; a model takes one fixed input shape. Pipeline files (`catalog/pipelines/`) have `summary`, `parameters`, `steps`, `output` and `providers`. Each entry of `steps` is parsed by one of two pydantic models, chosen by its key: a component reference (`{use: <name>, …options}`, run in the runner's process) or a model reference (`{model: <id>}`, a request to that model's replica; `catalog/pipelines/references.py`). Each parsed reference resolves itself into its component (a `Chained` is itself a step) or a `ModelStep`, two implementations of `PipelineStep` (`catalog/pipelines/steps.py`), so the rest of the code never asks which kind it holds. One value flows through the steps, starting as the run's slide. `tiles` names its `tile_size` and `mpp`, and its `stride_fraction` is a multiple of 1/16 that makes a whole-pixel stride. Loading checks the chain (`catalog/chain.py`: each step takes the value the one before gives; a value is compared by type, dtype, shape, count and resolution, and a component may refuse one it takes with its own `check`, told the producer, the last model since the split; the one walk records each step's link, the value and producer before it and what it takes and gives there, on `Pipeline.links`), derives the pipeline's inputs from what its components declare (the slide is always required) and binds options to the file's `parameters` (a name with a default; an option takes `{parameter: <name>}`; the loader refuses a parameter bound nowhere, a binding to an undeclared one, a default a bound option refuses and options with different schemas bound together, and takes each parameter's schema, bounds and description from its options; a caller's values run the same load again with the values bound in place of the defaults, `Pipeline.with_parameters`, so every check sees what the run uses and a refusal names the parameters). `output` names the one output (snake_case); the value the last step gives must be one item whose value type has a data format, or loading fails and says to end the steps with a gather such as `stitch` or `stack`. `prostate-heatmap.yaml` and `episeg-heatmap.yaml` mask tissue, tile, score the tiles and stitch the scores into a heatmap (EPISeg's 1024 px score map per tile is averaged into a grid at the read level's resolution; the test cluster doesn't deploy it); `virchow2-embeddings.yaml` and `prov-gigapath-embeddings.yaml` stack one embedding row per tissue tile into a table; Per-region measurement was left out for now ([future work](future-work.md)). |
| `src/components/slides/` | The team's slide reading for the pipeline components: `TileReader` picks the level closest to a resolution and reads tiles from it; which tiles to read is the item's validity band's call (`components.Validity.passes`); `tissue.py` detects tissue with ratiopath for `tissue_otsu`; `mask_file.py` reads the mask `mask_input` takes. |
| `src/model_service/pipeline_runner/` | `run_pipeline(pipeline, inputs, output, models)`, a plain async function that runs any resolved pipeline with 2 read threads and at least as many tiles in flight as its largest model batch, progress per key, per-step timing, failure codes, key-order delivery to gathers, and an all-or-nothing write of the output. `compile_plan` (`plan.py`) cuts the pipeline into stages that end in a gather, with a new instance of each component and a mapper per model (a gather ending the list is no extra stage, and the last stage has no split when a model maps the whole slide to one item); it trusts the load-time walk and is the one place that sorts transforms, model steps, splits and gathers. `run_plan` (`engine.py`) runs the stages in turn. A stage maps its one starting item, splits it, and streams the pieces through the remaining maps into its gather (in flight at least the stage's largest model batch, key-order delivery, dropped keys still counted); model steps get bare arrays and the runner puts back placements and the validity band, rescales `Placement.scale` and adds `model_id` and `summary_names` (`ModelMapper` in `plan.py`). A gather's result is an item that may be a memory map in the system temp folder; it is released once the next stage is done and on any failure or cancellation (`engine.py`), so a deployment needs local disk for its largest stitched map. The final item is written in its value type's format into a hidden staging directory (`staging.py`) and moved into place only once the whole run succeeded, so a failed or cancelled run leaves the destination as it was. Progress is the completed stages plus the current stage's share of keys over the stage count, which for a one-stage pipeline is the keys' share. On the test cluster, 3 of the 4 pipelines (prostate-heatmap, virchow2-embeddings, prov-gigapath-embeddings) matched the golden references recorded on 2026-11-22 within their tolerances before the split, map and gather rewrite ([record](../operations/golden-references-2026-11-22.md)); the rewrite is checked locally against exact fixtures, and the live check is pending ([record](../operations/split-gather-masks-2026-11-29.md)). episeg-heatmap has no references. `PipelineReplica` (`replica.py`) runs one request: it reads back the resolved document and its digest, compares each model's `describe()` digest with it (`model_contract_mismatch` on a difference) once, before the first stage, resolves inputs and the output path below an allowed shared-storage root and runs before the deadline. `serve.py` is its Serve wrapper, deployed as the one `pipeline-runner` application under `/pipelines`. |
| `src/components/value_types/` | The value types a `Value` names (`slide`, `image`, `scores`, `embedding`, `table`, `value`, `regions`): one light module each declares a `VALUE_TYPE` with its data format (a versioned vendor media type, a dataclass, a writer and `read`) and a `writer` that writes one item in that format, found by a scan of the package. `score_grid` v2 is the heatmap's npz layout, NaN where no tile scored (`application/vnd.rationai.score-grid+npz; version=2`); `embedding_table` v3 is the tile-embeddings HDF5 layout, (tiles, summaries, dim) features (`application/vnd.rationai.embedding-table+hdf5; version=3`, the file's own `schema_version`), with a `TableWriter` that appends rows; `value` and `regions` (which callers send as the region input) are the others. |
| `src/model_service/model_host/` | The generic host that serves every model. `ModelHost` (a plain class) batches, guards inputs and outputs against the declaration, answers the raw route and reports `describe()`, which it also logs when built. The raw route (`replies.py`) has one contract for every model: an LZ4 frame of the declared input with its shape in `x-input-shape`, answered by an LZ4 frame of the float32 output, after `post:`, with its shape in `x-output-shape`; a refused request (400, 422) answers the control plane's error envelope. `serve.py` is its Serve wrapper, which serves `describe()` as `GET /<id>/describe` too (`model_service.model_host.serve:app`); `deployment.py` defines the Serve application each model deploys as. `virchow2` (the `huggingface` loader, the `timm` runtime and the `cls_mean_pool` post transform) declares timm's pretrained transform as `resize`, `center_crop` and `normalize` pre transforms. `prov-gigapath` takes 256 px tiles and declares its official transform as `resize` (256, a no-op on these tiles), `center_crop` (224) and `normalize` pre transforms. `prostate-classifier-1` turns its graph's `(N, 1)` into one `(1, 1, 1)` score with `class_scores`. `episeg-1` applies its ONNX Runtime session options (four intra-op threads, all graph optimisations, sequential execution). What of this is checked live is in the [model contract record](../operations/model-contract-changes-2026-11-30.md). The chart deploys every model on it; the test cluster deploys `prostate-classifier-1`, `virchow2` and `prov-gigapath` (EPISeg's weights are unreachable there), the base values all four. |
| `src/model_service/reference/`, `tools/generate.py` | The generated files: the model and pipeline JSON Schemas in `catalog/.schemas/` (with a patch variant that requires nothing), the `yaml-language-server` line at the top of each catalog file, and the pages in `docs/reference/`. They come from the component classes, the format modules and `catalog/`; `tests/test_generated.py` fails when a committed copy is stale. |

### Interfaces

Interfaces between parts are abstract base classes (`ABC` with
`@abstractmethod`), and every implementation inherits its interface:
`InputAccess`, `InputAccessFactory`, `ProviderAdapter`,
`ExecutionStorage`, `EmpaiaGateway` and the rest. A class missing a method
then fails when it is created, not when the method is first called. Test fakes
need not inherit them. Three are `Protocol`s instead: the control plane's `Scheduler`
and the scheduler's `PipelineDispatch`, because the core scheduler must not
import the control plane, and `EmpaiaGatewayFactory`, which a plain function
implements.

### Providers

A provider is a package that plugs into the control plane and the pipeline runner
through two modules, which the composition roots
(`composition/control_plane.py`, `composition/pipeline_runner.py`) import by
name:

- `control_plane` gives a `ControlPlaneContribution`: the scheduler adapter
  that admits and finishes its jobs, any routes of its own (EMPAIA's
  `/v1/empaia`), and work to run in the background (EMPAIA's app
  registration);
- `runner` gives the pipeline runner the access adapters for the inputs its
  jobs hand out, by input access kind.

Providers name themselves and their input access kinds; the runner, the
catalog and the scheduler know none of them. How a pipeline appears in EMPAIA
is its `providers.empaia` section, made into an app from the converters' and
publishers' fragments (`providers/empaia/ead/apps.py`). The control plane's public
pipeline routes are the shared-storage provider's front door and build on its
request body. Adding a provider means a package and one line in each
composition root.

## A request, end to end

1. The caller names a pipeline in the URL; the body gives inputs, their
   access, parameter values (`parameters`) and an output path.
2. The control plane resolves the pipeline with the parameter values and checks the inputs.
3. Synchronous: it sends the resolved document and the invocation to the
   pipeline runner (`/pipelines/`). Scheduled: it stores both on the execution,
   and every attempt sends that document.
4. The runner checks each model's `describe()` digest against the
   document, and its weights revision where the model file pins one
   (see below), opens inputs through an access adapter, runs, and commits its
   output whole or not at all. Scheduled attempts write under
   `.attempts/<execution>/<hash of attempt token>/` so a stale attempt never
   overwrites a newer one.
5. Provider finish delivers the result. Shared storage moves the accepted
   artifacts to their requested paths, stores those paths in the result and
   removes the execution's attempt directories; EMPAIA publishes to the
   AppService.

### Which weights a model runs

The digest covers the model file, so a replica deployed from another
file is refused. The file names its weights, but only some names fix the
bytes:

- `huggingface` pins a commit, so the runner compares `describe()`'s
  `weights_revision` (`<repo>@<commit>`) with the file's.
- `mlflow` names a run's artifact by URI, and an artifact can be overwritten
  under the same URI. The loader checksums what it downloaded, so
  `describe()` and the replica's start-up log show
  `<uri>@sha256:<hex>`. With `sha256:` in the file, a download with other
  bytes fails the replica's start and the runner compares the revision too.
  Without it, which the catalog's MLflow models have today, nothing checks
  the bytes: a changed artifact is visible in `describe()` but runs.
- `local` names a path; the bytes at it are not checked.

A scheduled pipeline (`POST /v1/pipelines/{a}/schedule`, the synchronous
run's body with `requested_timeout_seconds` instead of a deadline and an
`Idempotency-Key` header holding a UUID) is resolved once, at admission: the scheduler
resolves the pipeline with the caller's parameters, checks the inputs and
stores the resolved document and its digest on the execution. Every attempt,
retries included, sends that stored document to the pipeline runner, so a
catalog change after admission doesn't change what runs; the runner's
`describe()` check turns a changed model into `model_contract_mismatch`.
An execution's identity is its pipeline ID, the pipeline digest and the
models it calls. `GET /v1/models` lists each
model's declaration, digest and the pipelines calling it.

An execution has at most one piece of pending work: processing, publication,
or a failure or cancellation report. The stored `work_kind` names it, and
`scheduler/transitions/work.py` maps each name to a `Work` object that answers
for it: its attempt counter and retry policy, its deadline, the capacity it
holds, its status while leased or waiting, and how it ends. Processing runs on
the pipeline runner. Publication and the reports are `ProviderWork`: they run on
the provider and share the mutation mark, the flag an attempt sets before its
first external write, so an attempt interrupted after the mark is never
repeated. A report only tells an outcome already decided, so
every way of ending one drops it. A new kind needs its `WORK` entry, or the
import fails; the transition that queues it; and a migration widening the
column's `CHECK`. Only the first is checked.

Raw tiles don't pass through the control plane: callers post them straight to the
model's Ray Serve route, `POST /{m}/`
([raw inference](../available-models.md)). `POST /v1/executions/lookup` polls
many executions at once.

## Capacity and failure behaviour

- One control plane runs up to `MAX_CONCURRENT_EXECUTIONS` claims. A scheduled
  attempt takes a slot in every model its pipeline calls, and is
  claimable only while each has one free, across all control-plane replicas. A model's
  slots are its file's `serving.max_concurrent_runs`, or `PER_MODEL_LIMIT`
  (default 1) when left out. A pipeline calling no model has its own pool,
  keyed by its ID, with `PER_MODEL_LIMIT` slots. Claims take turns under one
  PostgreSQL advisory lock, so two replicas never count the same free slot.
- A job waits for capacity in the queue, not in a running attempt. Before
  dispatch the scheduler asks the runner `GET /pipelines/ready`, and the runner
  asks each model `describe()` before opening any input. A runner or model
  with no replica answering within `RUNNER_READY_SECONDS` or
  `model_wait_seconds` (60 s each; e.g. its worker pod waits for a GPU) is a
  rejection: the job goes back to the queue with backoff, without spending an
  attempt, and holds no slot while it backs off. Each rejection is logged as
  a warning. Ray keeps starting the replica. Keep `MAXIMUM_BACKOFF_SECONDS`
  well under every deployment's `downscale_delay_s`, so a replica that came up
  is still there when the job returns. The wait ends at the job's deadline,
  so a runner that never becomes ready (a wrong `RAY_SERVE_ORIGIN`, a broken
  image) ends jobs as `execution_deadline_exceeded`.
- The pipeline runner returns 429 when full; the scheduler requeues without
  spending an attempt. Ray Serve's own non-JSON 503 (replica queue full, none
  running) counts the same. Synchronous callers get 429, with `Retry-After`
  when the runner or Ray sent one; a cold runner or model answers so after
  60 s.
- A replica lost mid-run is expected to be waited for in place (read from
  Ray's source, not seen live), bounded only by the deadline; the run keeps
  its slots, and its lease, meanwhile, so a control-plane restart then costs
  an attempt.
- Only a claim decrypts an execution's provider context, and it is erased once
  no work is left. A context that cannot be decrypted ends only its execution
  (`protected_context_unreadable`, or its outcome if it already had one, with
  no report) and its stored bytes are kept.
- A stored execution this version cannot decode (an older invocation or
  result shape) fails in place as `stored_execution_undecodable`, with no
  report; claims and maintenance go on with the rest.
- An EMPAIA 429 on a write is a refusal, so it may be retried; a 5xx may have
  applied, so its outcome is unknown. The deadline applies to publication too:
  one that ends past it is recorded as outcome unknown.
- Delivery is at least once. A lost control-plane replica lets its lease expire and another
  attempt runs. Lease renewal survives short database outages.
- A failed or uncertain EMPAIA publication reports failure to EMPAIA, so the
  job does not stay open.

The scheduler runs outside Ray Serve so admission, polling and cancellation keep
working while compute is down; see
[ADR 0001](../adr/0001-run-scheduler-outside-ray-serve.md).

## Known limits

- A deploy interrupts the runs in flight. A scheduled run's lease then
  expires and another attempt starts from the beginning; a synchronous
  caller gets an error and has to call again.
- A model redeployed in the middle of a run can answer some of its tiles
  with the old version and some with the new one. The digest check happens
  once, when the run starts.
- A model call has no timeout of its own. The run's deadline is the only
  bound, so a stuck replica holds the run until the deadline passes.
- One tile that fails fails the whole run, and the retry starts again from
  the first tile.
- The pipeline runner trusts everything that reaches it on the cluster
  network. Authentication and hardening between processes are a separate
  piece of work.
- Transforms can't load weights of their own yet; only a model's loader
  fetches weights.
