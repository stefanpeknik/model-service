# Development Setup

This guide covers getting a working checkout and the commands to run before every commit. The tests need no database and no cluster.

## Prerequisites

- Python 3.12 or newer.
- [`uv`](https://docs.astral.sh/uv/). Every Python command runs through it.
- Access to the EMPAIA SDK. It is a `git` source in `pyproject.toml` that points to a private repository; access comes from the maintainers. Without it neither `uv sync` nor the image builds work.
- `helm`, optional. Without it the chart tests skip.

## Install

```bash
export UV_CACHE_DIR=.cache/uv
uv sync --all-extras --no-extra gpu --group docs
```

The catalog tests need the `control-plane` extra, so plain `uv sync` is not enough. `cpu` and `gpu` conflict; use `cpu` on a development machine. The first run downloads PyTorch.

## Check Your Change

While you edit a catalog file, run the catalog tests:

```bash
uv run pytest tests/catalog
```

They load `catalog/` on its own and once per environment folder, so a broken patch fails here too. One run lists every mistake in every file as `<file>:<YAML path>: <what's wrong>. <what would fit>. Hint: <how to fix>`, for example:

```text
catalog/models/my-model.yaml:runtime.thread: unknown option `thread`. Options of `onnx`: fp16, optimization_level, tensorrt, threads, workspace_gib. Hint: did you mean `threads`?
```

On a cluster the same errors name `catalog.json`, the file the chart merges the patches into; only this test names the patch file.

After you change `catalog/`, `src/components/` or `src/components/value_types/`, regenerate the JSON Schemas in `catalog/.schemas/`, the schema line at the top of every catalog file, and `docs/reference/`, and commit the result with your change:

```bash
PYTHONPATH=src uv run tools/generate.py
```

`tests/test_generated.py` fails until you do. Never edit `docs/reference/` by hand.

Before you commit, run the whole suite, the linter and the type checker:

```bash
uv run pytest
uv run ruff check
uv run ruff format
uv run mypy src
```

`tests/deploy` renders the chart with the example environments and skips without `helm`.

## Editor Support

Every catalog file starts with a line such as:

```yaml
# yaml-language-server: $schema=../.schemas/models.schema.json
```

An editor with the YAML language server then completes keys and lists each component's options. The schema can't follow a value through a pipeline's steps, so `uv run pytest tests/catalog` stays the real check.

## Build These Docs

```bash
uv run mkdocs serve
uv run mkdocs build --strict
```

## Live Tests

Tests marked `live` compare a deployed service with reference outputs and skip unless selected:

```bash
uv run pytest -m live
```

They need reference outputs recorded from your own deployment with `tests/live/generate_references.py`. They read run outputs from the cluster, so set `MODEL_SERVICE_LIVE_NAMESPACE` to your namespace. The header of `tests/live/test_golden.py` lists the other environment variables that point them at a deployment and at the references.

## Related Guides

- [Adding New Models](adding-models.md)
- [Adding New Pipelines](adding-pipelines.md)
- [Writing Components](writing-components.md)
- [Deployment Guide](deployment-guide.md)
