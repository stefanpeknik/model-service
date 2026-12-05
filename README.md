# Model Service

Model Service runs pathology models and whole-slide pipelines on Ray Serve
and Kubernetes. A model is one YAML file that names its weights, runtime and
input and output. A pipeline is one YAML file that turns a slide into one
output file, such as a heatmap or a table of embeddings. A control plane
serves the HTTP API and runs pipelines as durable jobs.

## In short

- **A new model is one file** in `catalog/models/`. No Python, no Dockerfile.
- **A new pipeline is one file** in `catalog/pipelines/`: an ordered list of
  steps built from existing components and models.
- **Code is needed only for a missing component**: a loader, runtime,
  transform, split, gather or data format, written as one class in
  `src/components/`.
- **Every file is checked before it runs.** `uv run pytest tests/catalog`
  loads the whole catalog and reports each mistake with the file, the YAML
  path, what would fit and how to fix it.
- **A pipeline can be offered as an EMPAIA app** by adding a
  `providers.empaia` section to its file.

## Documentation

The documentation is in `docs/` and builds with MkDocs. Start at
[docs/index.md](docs/index.md).

| I want to | Read |
| --- | --- |
| Run a model or pipeline that is already deployed | [Quick Start](docs/get-started/quick-start.md) |
| Set up a checkout | [Development Setup](docs/guides/development.md) |
| Add a model | [Adding a Model](docs/guides/adding-models.md) |
| Add a pipeline | [Adding a Pipeline](docs/guides/adding-pipelines.md) |
| Write a component or a data format | [Writing a Component](docs/guides/writing-components.md) |
| Deploy and operate the service | [Deployment Guide](docs/guides/deployment-guide.md) |
| Understand how it is built | [Architecture Overview](docs/architecture/overview.md) |
| Look up a component, model, pipeline or format | [docs/reference/](docs/reference/components.md) (generated) |

## Use it

The control plane lists what is deployed, runs pipelines and reports on
them. `$API` is its base URL.

```bash
# What can I run?
curl "$API/v1/pipelines"

# Schedule a pipeline on a slide that lies on shared storage.
curl -X POST "$API/v1/pipelines/prostate-heatmap/schedule" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: $(uuidgen)" \
  -d '{
        "inputs": {"slide": {"kind": "shared_path", "path": "slides/a.mrxs"}},
        "input_access": {"kind": "shared_storage", "state": {"root": "/mnt/shared"}},
        "output_path": "out/a-heatmap.npz"
      }'

# Poll the execution the reply names until it is succeeded, failed or cancelled.
curl "$API/v1/executions/<execution-id>"
```

`root` must lie within a storage root the deployment allows. The
[Quick Start](docs/get-started/quick-start.md) walks through this, and the
[HTTP API](docs/guides/http-api.md) page lists every route.

## Layout

```text
catalog/
  models/            one YAML file per model; the file name is its ID
  pipelines/         one YAML file per pipeline
src/
  components/        the classes catalog files name with `use:`, and the data formats
  model_service/     the service: catalog loader, control plane, model host, pipeline runner
deploy/
  helm/              the Helm chart, with one folder per environment
  images/            Dockerfiles
tools/generate.py    writes the JSON Schemas and docs/reference/
tests/               the test suite; tests/catalog checks the catalog files
docs/                this documentation
```

## Develop

Python 3.12 or newer and [uv](https://docs.astral.sh/uv/) are required. Some
dependencies come from a private Git repository over SSH, so the install
needs access to it.

```bash
export UV_CACHE_DIR=.cache/uv
uv sync --all-extras --no-extra gpu --group docs   # install

uv run pytest tests/catalog                        # check the catalog files
uv run pytest                                      # the whole suite
PYTHONPATH=src uv run tools/generate.py            # regenerate schemas and reference docs
uv run ruff check                                  # lint
uv run mkdocs serve                                # preview the documentation
```

Details are in [Development Setup](docs/guides/development.md).

## Support

- **Issues:** Report bugs or request features via [GitHub Issues](https://github.com/RationAI/model-service/issues)
- **Contact:** RationAI team at Masaryk University

## License

This project is licensed under the MIT License. See the `LICENSE` file for details.

## Authors

Developed and maintained by the RationAI team at Masaryk University, Faculty of Informatics.
