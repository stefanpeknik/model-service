# Development setup

Get a working checkout and learn the commands you run before every commit. Do
this once before [adding a model](adding-models.md) or
[adding a pipeline](adding-pipelines.md).

## What you need

- Python 3.12 or newer.
- [`uv`](https://docs.astral.sh/uv/). Every Python command in this repository
  runs through it.
- SSH access to the Git host of the EMPAIA SDK fork. The `control-plane` and
  `pipeline-runner` extras install `rationai-empaia` from that fork over SSH,
  as `[tool.uv.sources]` in `pyproject.toml` shows.
- `helm`, optional. Without it the chart tests skip.

No database and no cluster are needed. The scheduler tests use in-memory
storage.

## Install

```sh
export UV_CACHE_DIR=.cache/uv
uv sync --all-extras --no-extra gpu --group docs
```

`UV_CACHE_DIR` keeps uv's cache inside the checkout. Export it in every shell
you work in.

Plain `uv sync` is not enough. The catalog tests import `jsonschema`, which
only the `control-plane` extra installs. Each extra holds what one process
needs:

| Extra | Process |
| --- | --- |
| `control-plane` | The control plane with its HTTP API, scheduler and EMPAIA provider |
| `pipeline-runner` | The pipeline runner on Ray Serve, which reads slides and writes outputs |
| `models` | Model replicas on Ray Serve |
| `cpu` or `gpu` | ONNX Runtime and PyTorch builds. Install exactly one |

`cpu` and `gpu` conflict because both ONNX Runtime packages install the same
module. Use `cpu` on a development machine, which the command above does by
leaving `gpu` out. The `docs` group adds MkDocs for
[building these pages](#build-these-docs).

## Check your change

While you edit a catalog file, run the catalog tests. They take about a second:

```sh
uv run pytest tests/catalog
```

They load `catalog/` on its own and once more for every environment folder
under `deploy/helm/environments/`, so a patch that breaks a model fails here
too.

Before you commit, run the whole suite:

```sh
uv run pytest
```

Two groups of tests skip by default:

- The chart tests in `tests/deploy/test_chart.py` skip when `helm` is not on
  your `PATH`.
- Tests marked `live` call a deployed service. See [Live tests](#live-tests).

## Regenerate schemas and reference

Some files are generated from the code and the catalog:

- `catalog/.schemas/*.schema.json`, the JSON Schemas of model files, pipeline
  files and their environment patches
- the `# yaml-language-server: $schema=…` first line of every catalog file and
  patch
- `docs/reference/components.md`, `models.md`, `pipelines.md` and `formats.md`

After you change a file in `catalog/`, a component in `src/components/` or a
value type in `src/components/value_types/`, regenerate them and commit the
result with your change:

```sh
PYTHONPATH=src uv run tools/generate.py
```

The command prints each path it writes. With `--check` it writes nothing,
lists the stale files and exits with status 1:

```sh
PYTHONPATH=src uv run tools/generate.py --check
```

`tests/test_generated.py` runs the same check, so the suite fails until the
generated files are current. If the catalog does not load, the generator stops
and prints the catalog errors instead.

## Lint and types

```sh
uv run ruff check
uv run ruff format
uv run mypy src
```

Ruff reads `.ruff.toml` and fixes what it can on its own. Mypy reads
`.mypy.ini` and runs in strict mode with the pydantic plugin.

## Repository layout

```text
catalog/
  models/            one YAML file per model, the file name is the model ID
  pipelines/         one YAML file per pipeline
  .schemas/          generated JSON Schemas
src/
  components/        the classes catalog files name with `use:`
  model_service/     loads, checks and runs the catalog. You rarely edit it
deploy/
  helm/              the chart; `environments/<environment>/` holds one
                     environment's values and catalog patches
  images/            Dockerfiles
tools/generate.py    writes the schemas and docs/reference/
tests/               `tests/catalog` checks the catalog files
docs/                these pages; `docs/reference/` is generated
```

`deploy/helm/catalog` is a symlink to `catalog/`. There is one catalog.

## Editor support

Every catalog file starts with a line like this one, which the generator
writes:

```yaml
# yaml-language-server: $schema=../.schemas/models.schema.json
```

An editor that runs the YAML language server, such as VS Code with the YAML
extension, reads it and then completes keys, lists each component's options
and underlines mistakes as you type. You don't write the line yourself. Create
the file, run the generator and the line appears.

The schema catches misspelt keys and wrong types. It can't follow a value
through a pipeline's steps, so `uv run pytest tests/catalog` stays the real
check.

## Build these docs

```sh
uv run mkdocs serve
```

MkDocs serves the pages at `http://127.0.0.1:8000` and reloads on every save.
To check links the way a build does:

```sh
uv run mkdocs build --strict
```

## Live tests

Tests marked `live` compare a deployed service with recorded reference
outputs. `tests/conftest.py` skips them unless you select them:

```sh
uv run pytest -m live
```

They need a running deployment and read its addresses from
`MODEL_SERVICE_SERVE_URL` and `MODEL_SERVICE_CONTROL_PLANE_URL`, and the
reference set from `MODEL_SERVICE_GOLDEN_DIR`. The header of
`tests/live/test_golden.py` lists every variable. You don't need them to add a
model or a pipeline.
