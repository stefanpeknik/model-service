# Model Service

Model deployment infrastructure for RationAI using Ray Serve on Kubernetes. It runs pathology models and whole-slide pipelines that are YAML files in a catalog, behind a control plane that serves the HTTP API and runs pipelines as durable jobs.

This repository contains:

- `catalog/`: One YAML file per model (`models/`) and per pipeline (`pipelines/`). The file name is the ID.
- `deploy/helm/`: A Helm chart that renders and deploys a KubeRay `RayService`, the control plane and PostgreSQL, with one folder per environment.
- `deploy/images/`: Dockerfiles for the control plane and the Ray CPU and GPU images.
- `docs/`: MkDocs documentation and architecture guides.
- `src/components/`: The classes catalog files name with `use:` (loaders, runtimes, transforms, splits, gathers) and the data formats.
- `src/model_service/`: The service itself: catalog loader, control plane, model host and pipeline runner.
- `tests/`: The test suite. `tests/catalog` checks the catalog files.
- `tools/generate.py`: Writes the JSON Schemas and `docs/reference/`.

## Documentation

- MkDocs content: `docs/`
- Key pages:
  - `docs/available-models.md`
  - `docs/get-started/quick-start.md`
  - `docs/guides/deployment-guide.md`
  - `docs/guides/adding-models.md`
  - `docs/guides/adding-pipelines.md`
  - `docs/guides/writing-components.md`
  - `docs/guides/http-api.md`
  - `docs/guides/configuration-reference.md`
  - `docs/guides/troubleshooting.md`
  - `docs/architecture/overview.md`
  - `docs/architecture/request-lifecycle.md`
  - `docs/architecture/queues-and-backpressure.md`
  - `docs/architecture/empaia.md`
  - `docs/reference/` (generated)

## Quick Start (Kubernetes)

Full walkthrough: `docs/guides/deployment-guide.md` to deploy, `docs/get-started/quick-start.md` to run a pipeline.

### Prerequisites

- Kubernetes cluster with KubeRay operator installed
- `kubectl` configured for the cluster
- `helm` installed locally
- The images built and an environment folder `deploy/helm/environments/<environment>/` with `values.yaml` and `secrets.yaml`, as the deployment guide describes

### Deploy

```bash
helm upgrade --install <release-name> deploy/helm -n <namespace> \
  -f deploy/helm/environments/<environment>/values.yaml \
  -f deploy/helm/environments/<environment>/secrets.yaml
kubectl get rayservice <release-name> -n <namespace>
```

### Access locally

```bash
kubectl port-forward -n <namespace> svc/<release-name>-control-plane 8080:8080
export API=http://localhost:8080
```

### Test the reference pipeline (`prostate-heatmap`)

`catalog/pipelines/prostate-heatmap.yaml` scores each tile of a prostate slide into a heatmap. Schedule it on a slide that lies on shared storage:

```bash
# What can I run?
curl "$API/v1/pipelines"

curl -X POST "$API/v1/pipelines/prostate-heatmap/schedule" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: $(uuidgen)" \
  -d '{
        "inputs": {"slide": {"kind": "shared_path", "path": "slides/a.mrxs"}},
        "input_access": {"kind": "shared_storage", "state": {"root": "/mnt/data"}},
        "output_path": "out/a-heatmap.npz"
      }'

# Poll the execution the reply names until it is succeeded, failed or cancelled.
curl "$API/v1/executions/<execution-id>"
```

`root` must lie within a storage root the deployment allows, and `path` and `output_path` are relative to it.

### Clean up

```bash
helm uninstall <release-name> -n <namespace>
```

## Development

A new model or pipeline is one YAML file in `catalog/`. Python is needed only for a missing component. Setup, tests, the generator and linting are in `docs/guides/development.md`.

```bash
export UV_CACHE_DIR=.cache/uv
uv sync --all-extras --no-extra gpu --group docs
uv run pytest
```

## Support

- **Issues:** Report bugs or request features via [GitHub Issues](https://github.com/RationAI/model-service/issues)
- **Contact:** RationAI team at Masaryk University

## License

This project is licensed under the MIT License. See the `LICENSE` file for details.

## Authors

Developed and maintained by the RationAI team at Masaryk University, Faculty of Informatics.
