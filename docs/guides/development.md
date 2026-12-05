# Development Setup

How to get a working checkout, and the commands to run before every commit.

## Prerequisites

- Python 3.12 or newer.
- [`uv`](https://docs.astral.sh/uv/). Every Python command runs through it.
- An SSH key with read access to the `rationai-empaia` Git repository (the EMPAIA SDK, a `git` source in `pyproject.toml`). Without it `uv sync` fails.
- `helm`, optional. Without it the chart tests skip.

The tests need no database and no cluster.

## Install

```bash
export UV_CACHE_DIR=.cache/uv
uv sync --all-extras --no-extra gpu --group docs
```

Export `UV_CACHE_DIR` in every shell. Plain `uv sync` is not enough: the catalog tests need the `control-plane` extra. The first run downloads PyTorch.

Each extra holds what one process needs:

- `control-plane`: HTTP API, scheduler and EMPAIA provider.
- `pipeline-runner`: the pipeline runner on Ray Serve.
- `models`: model replicas on Ray Serve.
- `cpu` or `gpu`: ONNX Runtime and PyTorch builds. They conflict, so install exactly one. Use `cpu` on a development machine.

The `docs` group adds MkDocs.

## Check Your Change

While you edit a catalog file, run the catalog tests. They take about a second:

```bash
uv run pytest tests/catalog
```

They load `catalog/` on its own and once per environment folder, so a patch that breaks a model fails here too. A failure lists every mistake as `<file>:<YAML path>: <what's wrong>. <what would fit>. Hint: <how to fix>`.

Before you commit, run the whole suite:

```bash
uv run pytest
```

The chart tests skip without `helm`. Tests marked `live` skip unless selected, see [Live Tests](#live-tests).

## Regenerate Schemas and Reference

Generated from the code and the catalog:

- `catalog/.schemas/*.schema.json`
- the `# yaml-language-server: $schema=…` first line of every catalog file and patch
- `docs/reference/`

After you change `catalog/`, `src/components/` or `src/components/value_types/`, regenerate and commit the result with your change:

```bash
PYTHONPATH=src uv run tools/generate.py
```

`--check` writes nothing, lists the stale files and exits with status 1. `tests/test_generated.py` runs the same check.

## Lint and Types

```bash
uv run ruff check
uv run ruff format
uv run mypy src
```

`.ruff.toml` turns fixing on, so `ruff check` rewrites what it can fix. Mypy runs in strict mode.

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

`deploy/helm/catalog` is a symlink to `catalog/`.

## Editor Support

The generator writes this first line into every catalog file:

```yaml
# yaml-language-server: $schema=../.schemas/models.schema.json
```

An editor with the YAML language server then completes keys, lists each component's options and underlines mistakes. The schema can't follow a value through a pipeline's steps, so `uv run pytest tests/catalog` stays the real check.

## Build These Docs

```bash
uv run mkdocs serve          # http://127.0.0.1:8000, reloads on save
uv run mkdocs build --strict # checks links
```

## Live Tests

Tests marked `live` compare a deployed service with recorded reference outputs:

```bash
uv run pytest -m live
```

The header of `tests/live/test_golden.py` lists the environment variables that point them at a deployment.

## Related Guides

- [Adding a Model](adding-models.md)
- [Adding a Pipeline](adding-pipelines.md)
- [Writing a Component](writing-components.md)
- [Deployment Guide](deployment-guide.md)
