# Model Service Documentation

## Overview

Model Service is a Helm based deployment framework for serving ML models and whole-slide pipelines on Kubernetes with Ray Serve.

Problem solved:
turn trained model weights into stable HTTP endpoints that can batch requests, scale replicas, and run on CPU or GPU workers, and chain them into pipelines that turn a whole slide into one output file.

Use this documentation when:

- you want to deploy a model as an API endpoint,
- you want to run a model over whole slides as a pipeline,
- you need to tune throughput and latency,
- or you operate multi-model workloads on one Ray cluster.

## What You Get

- Ray Serve applications managed by a Helm chart in `deploy/helm/`.
- Per-model configuration in `catalog/models/`, and per-pipeline configuration in `catalog/pipelines/`.
- Per-cluster values, worker profiles and patches in `deploy/helm/environments/<environment>/`.
- A control plane that schedules pipeline runs over HTTP, with retries, deadlines and cancellation.
- Operational guides for deployment, scaling, and troubleshooting.

## What Changed

If you know the earlier version of this repository:

- Models are YAML files in `catalog/models/` that one generic model host loads, instead of Python classes in `models/`. See [Adding New Models](guides/adding-models.md).
- The code ships in the images. Ray no longer downloads a `working_dir` archive. See the [Deployment Guide](guides/deployment-guide.md).
- The chart moved from `helm/rayservice/` to `deploy/helm/`, and each cluster's settings live in `deploy/helm/environments/`. See the [Configuration Reference](guides/configuration-reference.md).
- Pipelines in `catalog/pipelines/` and a control plane with a PostgreSQL database replace the heatmap builder. See [Adding New Pipelines](guides/adding-pipelines.md) and the [HTTP API](guides/http-api.md).
- The raw model route takes channels-first input with an `x-input-shape` header and always returns `float32`. The `x-output-dtype` and `x-pool-tokens` headers are gone. See [Available Models](available-models.md).
- An embedding is `(summaries, dim)`, as the model file's `output` declares.

## Two Ways to Use the Service

If you were given the URL of a running service, you only need the [HTTP API](guides/http-api.md). Deploying is for whoever runs the cluster.

Depending on your goal, you will either run a pre-built model or pipeline or deploy a new one:

1. **Run an existing model or pipeline**
   If the model you need is already in [Available Models](available-models.md), you build the images, create an environment, and install the chart.
   _Action:_ Go to [Quick Start](get-started/quick-start.md).

2. **Deploy a new model or pipeline**
   If you're bringing a new model, follow the [Deployment Guide](guides/deployment-guide.md) which will guide you through the entire flow: model file, Helm config, and deployment.
   _Action:_ Go to [Adding New Models](guides/adding-models.md) and [Adding New Pipelines](guides/adding-pipelines.md).

## Start Here

### I want to run an existing model

If the model is already in the catalog and you just need to spin it up on the cluster.

1. [Quick Start](get-started/quick-start.md)
2. [Deployment Guide](guides/deployment-guide.md) (steps 2+: Helm config and deploy)
3. [HTTP API](guides/http-api.md) (to run its pipelines)
4. [Troubleshooting](guides/troubleshooting.md)

### I want to deploy a new model

If you are bringing a new model or pipeline.

Start with the [Deployment Guide](guides/deployment-guide.md):

1. **Step 1**: Prepare the model file → this will point you to [Adding New Models](guides/adding-models.md), and to [Adding New Pipelines](guides/adding-pipelines.md) to run it over whole slides (including as an EMPAIA app)
2. **Step 2–6**: Return to [Deployment Guide](guides/deployment-guide.md) for Helm config and deployment
3. [Writing Components](guides/writing-components.md) (only if a loader, runtime or transform you need is missing)
4. [Optimization Guide](guides/optimization-guide.md) (optional, for tuning performance)
5. [Troubleshooting](guides/troubleshooting.md) (if anything goes wrong)

## Documentation Map

### Getting Started

- [Quick Start](get-started/quick-start.md): first deployment using a dedicated test release name.

### Guides

- [Adding New Models](guides/adding-models.md): write the model file and check it.
- [Adding New Pipelines](guides/adding-pipelines.md): chain components and models into a whole-slide pipeline.
- [Writing Components](guides/writing-components.md): add a loader, runtime, transform or other piece the catalog can name.
- [Deployment Guide](guides/deployment-guide.md): safe deployment workflow and production checklist.
- [Configuration Reference](guides/configuration-reference.md): source of truth for Helm and Ray Serve settings.
- [Optimization Guide](guides/optimization-guide.md): TensorRT, precision, batch tuning, and session options.
- [HTTP API](guides/http-api.md): schedule pipeline runs and read their status.
- [Troubleshooting](guides/troubleshooting.md): diagnostics for deployment and runtime failures.
- [Development Setup](guides/development.md): install, and the commands that check a change.

### Models

- [Available Models](available-models.md): list of pre-configured models with endpoints and SDK patterns.

### Architecture

- [Overview](architecture/overview.md): system components and scaling model.
- [Request Lifecycle](architecture/request-lifecycle.md): end-to-end request flow.
- [Queues and Backpressure](architecture/queues-and-backpressure.md): overload behavior and queue tuning.
- [Batching](architecture/batching.md): how request coalescing works per replica.
- [EMPAIA Integration](architecture/empaia.md): how a pipeline becomes an EMPAIA app.

### Reference

Generated from the code by `tools/generate.py`.

- [Components](reference/components.md), [Models](reference/models.md), [Pipelines](reference/pipelines.md) and [Data Formats](reference/formats.md).

## Important Notes

- Use a dedicated test release name (for example `model-service-<test>`) while experimenting.
- Start from an example worker profile in `deploy/helm/environments/` and change it only for specific hardware or scheduling behavior.
- Tune model and pipeline settings first, worker templates second.

## Glossary

- RayService: KubeRay custom resource managing a Ray cluster plus Serve applications.
- Deployment (Ray Serve): scalable unit running one part of model code.
- Replica: one running instance of a deployment.
- Worker group: pool of Ray worker pods with its own resource profile.

The full list of terms is in the [Glossary](glossary.md).

## Related Links

- [GitHub repository](https://github.com/RationAI/model-service)
- [KubeRay installation guide](https://docs.ray.io/en/latest/cluster/kubernetes/getting-started/kuberay-operator-installation.html)
- [Ray Serve on Kubernetes](https://docs.ray.io/en/latest/serve/production-guide/kubernetes.html)
