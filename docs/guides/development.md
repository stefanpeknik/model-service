# Development Setup

This guide covers how to get a working checkout and the commands to run before every commit. Do this once before [adding a model](adding-models.md) or [adding a pipeline](adding-pipelines.md).

## Prerequisites

- Python 3.12 or newer.
- [`uv`](https://docs.astral.sh/uv/). Every Python command in this repository runs through it.
- Read access over SSH to the `rationai-empaia` Git repository. The `control-plane` and `pipeline-runner` extras depend on `rationai-empaia`, the EMPAIA SDK, and `[tool.uv.sources]` in `pyproject.toml` declares it as a `git` source with an `ssh://` URL and a pinned `rev`. The user who runs the install needs an SSH key with read access to that repository, otherwise `uv sync` fails.
- `helm`, optional. Without it the chart tests skip.

The tests need no database and no cluster.

## Install

```bash
export UV_CACHE_DIR=.cache/uv
uv sync --all-extras --no-extra gpu --group docs
```

`UV_CACHE_DIR` keeps uv's cache inside the checkout. Export it in every shell you work in.

Plain `uv sync` is not enough. The catalog tests import `jsonschema`, which only the `control-plane` extra installs. The install downloads PyTorch, so the first run takes a while.

Each extra holds what one process needs:

- `control-plane`: the control plane with its HTTP API, scheduler and EMPAIA provider.
- `pipeline-runner`: the pipeline runner on Ray Serve, which reads slides and writes outputs.
- `models`: model replicas on Ray Serve.
- `cpu` or `gpu`: ONNX Runtime and PyTorch builds. Install exactly one.

`cpu` and `gpu` conflict because both ONNX Runtime packages install the same module. Use `cpu` on a development machine, which the command above does by leaving `gpu` out. The `docs` group adds MkDocs for [building these pages](#build-these-docs).

## Check Your Change

While you edit a catalog file, run the catalog tests. They take about a second:

```bash
uv run pytest tests/catalog
```

They load `catalog/` on its own and once more for every environment folder under `deploy/helm/environments/`, so a patch that breaks a model fails here too. A failure lists every mistake as `<file>:<YAML path>: <what's wrong>. <what would fit>. Hint: <how to fix>`.

Before you commit, run the whole suite:

```bash
uv run pytest
```

Two groups of tests skip by default:

- The chart tests in `tests/deploy/test_chart.py` skip when `helm` is not on your `PATH`.
- Tests marked `live` call a deployed service. See [Live Tests](#live-tests).

## Regenerate Schemas and Reference

Some files are generated from the code and the catalog:

- `catalog/.schemas/*.schema.json`, the JSON Schemas of model files, pipeline files and their environment patches
- the `# yaml-language-server: $schema=…` first line of every catalog file and patch
- `docs/reference/components.md`, `models.md`, `pipelines.md` and `formats.md`

After you change a file in `catalog/`, a component in `src/components/` or a value type in `src/components/value_types/`, regenerate them and commit the result with your change:

```bash
PYTHONPATH=src uv run tools/generate.py
```

The command prints each path it writes. With `--check` it writes nothing, lists the stale files and exits with status 1:

```bash
PYTHONPATH=src uv run tools/generate.py --check
```

`tests/test_generated.py` runs the same check, so the suite fails until the generated files are current. If the catalog does not load, the generator stops and prints the catalog errors instead.

## Lint and Types

```bash
uv run ruff check
uv run ruff format
uv run mypy src
```

Ruff reads `.ruff.toml`, which turns fixing on, so `ruff check` rewrites what it can fix. Mypy reads `.mypy.ini` and runs in strict mode with the pydantic plugin. It takes about half a minute.

## Repository Layout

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

## Editor Support

Every catalog file starts with a line like this one, which the generator writes:

```yaml
# yaml-language-server: $schema=../.schemas/models.schema.json
```

An editor that runs the YAML language server, such as VS Code with the YAML extension, reads it and then completes keys, lists each component's options and underlines mistakes as you type. You don't write the line yourself. Create the file, run the generator and it adds the line.

The schema catches misspelt keys and wrong types. It can't follow a value through a pipeline's steps, so `uv run pytest tests/catalog` stays the real check.

## Build These Docs

```bash
uv run mkdocs serve
```

MkDocs serves the pages at `http://127.0.0.1:8000` and reloads on every save. To check links the way a build does:

```bash
uv run mkdocs build --strict
```

## Live Tests

Tests marked `live` compare a deployed service with recorded reference outputs. `tests/conftest.py` skips them unless you select them:

```bash
uv run pytest -m live
```

They need a running deployment. The header of `tests/live/test_golden.py` lists the environment variables that point them at it. You don't need them to add a model or a pipeline.

## Related Guides

- [Adding a Model](adding-models.md)
- [Adding a Pipeline](adding-pipelines.md)
- [Writing a Component](writing-components.md)
- [Deployment Guide](deployment-guide.md)
