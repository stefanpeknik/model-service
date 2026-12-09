# Architecture Overview

This section provides a structured overview of Model Service's architecture.

If you are new to the project, start here and then follow the links to the deeper pages. Terms are in the [Glossary](../glossary.md).

## Overview

Problem solved: run models and whole-slide pipelines, both YAML files in `catalog/`, as Ray Serve applications behind one HTTP API, while preserving clean service boundaries and independent scaling.

The diagram below summarizes the control plane outside Ray, the head-node Serve infrastructure and the worker-node execution plane used in this project.

## System Architecture

Model Service is built on Kubernetes + KubeRay + Ray Serve, with a FastAPI control plane and PostgreSQL beside the Ray cluster:

```text
          Client Request                          Client Request
   (pipelines, executions, EMPAIA)            (raw inference on one tile)
                 |                                       |
                 v                                       |
+-----------------------------+     +--------------+     |
|        Control Plane        |<--->|  PostgreSQL  |     |
|   (FastAPI, outside Ray)    |     | (executions) |     |
|  API, catalog, scheduler    |     +--------------+     |
+--------------+--------------+                          |
               | POST /pipelines/                        | POST /<model-id>/
               +---------------------------------------->|
                                                         v
+------------------------------------------------------------------+
|                           Head Node                              |
|                                                                  |
|    +--------------+                    +-------------------+     |
|    |  Controller  |<-------------------|    HTTP Proxy     |     |
|    | (Autoscaler) |   Update Config    |     (Ingress)     |     |
|    +------+-------+                    +---------+---------+     |
|           |                                      |               |
+-----------+--------------------------------------+---------------+
            | Manage                               | Route
            v                                      v
+------------------------------------------------------------------+
|                         Worker Nodes                             |
|                                                                  |
|  +------------------------------------------------------------+  |
|  |                Application: pipeline-runner                |  |
|  |  +----------------------+                                  |  |
|  |  | Deployment           |                                  |  |
|  |  | PipelineRunner       |                                  |  |
|  |  | +--------+ +--------+|                                  |  |
|  |  | |Replica | |Replica ||                                  |  |
|  |  | +--------+ +--------+|                                  |  |
|  |  +----------+-----------+                                  |  |
|  +-------------|----------------------------------------------+  |
|                | DeploymentHandle: describe(), infer(tile)       |
|                v                                                 |
|  +------------------------------------------------------------+  |
|  |          Application: <model-id> (one per model)           |  |
|  |  +----------------------+                                  |  |
|  |  |   Deployment Model   |                                  |  |
|  |  | +--------+ +--------+|                                  |  |
|  |  | |Replica | |Replica ||                                  |  |
|  |  | +--------+ +--------+|                                  |  |
|  |  +----------------------+                                  |  |
|  +------------------------------------------------------------+  |
|                                                                  |
|  +------------------------------------------------------------+  |
|  |          Application: <model-id>                           |  |
|  |               ...                                          |  |
|  +------------------------------------------------------------+  |
+------------------------------------------------------------------+
```

## Core Concepts & Hierarchy

A raw inference request flows through several layers of the system:

HTTP Proxy → Head Node → Worker Node → Application → Deployment → Replica.

A pipeline run starts further out: Control Plane → Pipeline Runner, which then calls each model's application through a Deployment Handle, down to its replicas.

Why this layering:

- Keep routing and control concerns in the head node.
- Keep model execution isolated in worker replicas.
- Allow multiple models (CPU/GPU) to coexist under one gateway.
- Keep admission, status and cancellation of pipeline runs outside Ray, so they keep working while Ray is down.

The main components are:

1. **Ray Service (The Platform)**: The Kubernetes Custom Resource (CR) that defines the entire Ray cluster and the Serve application(s) running on top of it.
2. **Ray Cluster**: The physical set of Kubernetes pods, consisting of a **Head Node** and multiple **Worker Nodes**.
3. **Infrastructure Actors**:
   - **Controller**: Manages the control plane, API calls, and autoscaling (does not handle requests).
   - **HTTP Proxy**: Ingress point that routes requests to applications.
4. **Serve Application (The Service Boundary)**: A standalone version of your code, including all its deployments and logic. Defined by an import path. Every model uses the same one, `model_service.model_host.serve:app` (the model host); the pipeline runner uses `model_service.composition.pipeline_runner:app`.
5. **Serve Deployment (The Functional Unit)**: A managed group of replicas. It defines scaling rules (`num_replicas`, `num_cpus`) and versioning.
6. **Replica (The Execution Unit)**: A single Ray actor process running the deployment code inside a Worker Node.
7. **Control Plane**: A FastAPI service outside Ray, with PostgreSQL. It serves the public API (`/v1/...`), holds the catalog, runs synchronous pipeline runs and schedules durable ones (executions). See [HTTP API](../guides/http-api.md).
8. **Providers**: Decide where a run's inputs come from and where its result goes. **Shared storage** reads and writes files below allowed roots on a mounted volume. **EMPAIA** fetches inputs from the App Service and publishes results to it, see [EMPAIA Integration](empaia.md).

### Serve application vs Serve deployment

- **Application**: deployable service boundary (routing, code entrypoint, runtime env).
- **Deployment**: scaling unit (replicas), concurrency/queue limits, and resource options.

### From the Catalog to Serve Applications

Models and pipelines are YAML files in `catalog/models/` and `catalog/pipelines/`, built from components in `src/components/`. See [Adding New Models](../guides/adding-models.md), [Adding New Pipelines](../guides/adding-pipelines.md) and [Writing Components](../guides/writing-components.md).

The Helm chart reads the files the values `models` and `pipelines` select, applies the environment's [patches](../guides/adding-models.md#environment-patches), and renders:

- One Serve application per model at `/<model-id>`, with the model's patched file in its `user_config` ([Configuration Reference](../guides/configuration-reference.md#2-application-definition)).
- The `pipeline-runner` application at `/pipelines`, when any pipeline is selected. It holds no catalog: each request carries the pipeline already resolved.
- A ConfigMap with the whole catalog, `catalog.json`, which the control plane reloads in place when it changes.

A catalog change needs a chart upgrade but no image build, and the control plane and the Ray cluster keep running. A changed model file changes that application's `user_config`, so its replicas build a new model host and load the weights again. A changed `resources` block replaces the model's replicas.

### Internal Mechanisms

For detailed information on how batching works, including the configuration API and internal buffering mechanisms, see [Batching](batching.md).

For request lifecycle and queueing details, see [Request Lifecycle](request-lifecycle.md) and [Queues and Backpressure](queues-and-backpressure.md).

## Scaling Architecture

### Horizontal Scaling (Replicas)

Models scale horizontally by adding/removing replicas.

**Autoscaling Triggers:**

- `target_ongoing_requests`: Target requests per replica (`serving.target_ongoing_requests` in the model file; half of `batching.max_size` by default)
- Scale up when: requests > (replicas × target)
- Scale down when: requests < (replicas × target)

Replica bounds come from `serving.min_replicas` (0 by default) and `serving.max_replicas` (4 by default). The pipeline runner scales the same way, configured under `pipelineRunner.deployment` in the chart values.

### Vertical Scaling (Workers)

Ray cluster scales by adding/removing worker pods. Each worker group is a file in `deploy/helm/environments/<environment>/workers/`, listed in the environment's `workers` value:

```yaml
groupName: cpu-workers
minReplicas: 0
maxReplicas: 4
```

### Resource Sizing (Pods vs Replicas)

It is important to distinguish between **Kubernetes Resources** (Pods) and **Ray Resources** (Replicas).

- **Replica Sizing (`resources` in the model file)**: Defines how much logical resource one model copy needs (e.g., `cpus: 4`, `gpus: 1`, `memory_gib: 12`). The chart turns it into the replica's `ray_actor_options`.
- **Pod Sizing (`resources.limits`)**: Defines how big the physical container is.

**Rule of Thumb**: Ensure your Pods are large enough to fit at least one (or N) replicas plus overhead (Python runtime, Object Store).
i.e., `Pod CPU >= Replicas × cpus + Overhead`.

## Autoscaling Architecture

The Ray Serve Autoscaler runs inside the **Controller** actor and manages the number of replicas dynamically.

1. **Metrics Collection**: Replicas and DeploymentHandle push metrics (queue size, active queries) to the Controller.
2. **Decision Making**: The Autoscaler periodically checks these metrics against targets (like `target_ongoing_requests`).
3. **Scaling Action**: The Controller adds or removes Replica actors to meet demand.

When a new replica does not fit on the running workers, the KubeRay autoscaler adds a worker pod from a group that can hold it, and removes workers that have been idle for 60 seconds.

## Fault Tolerance

Ray Serve is designed to be resilient to failures:

- **Replica Failure**: If a Replica actor crashes, the Controller detects it and starts a new one to replace it. Request routing automatically updates.
- **Proxy Failure**: If the Proxy actor fails, the Controller restarts it.
- **Controller Failure**: If the Controller itself fails, Ray (via GCS) restarts it. Autoscaling pauses during downtime but resumes upon recovery.
- **Node Failure**: KubeRay (managing the cluster) detects node failures and provisions new pods. Ray Serve then eventually schedules actors on the new nodes.

Pipeline runs add their own recovery on top:

- **Model Call Failure**: The pipeline runner tries each model call three times, then fails the run with `model_failed`.
- **Runner or Ray Failure**: A scheduled run's attempt is retried from the first tile, up to the configured number of attempts. A synchronous caller has to call again.
- **Control-Plane Failure**: The lease of a running attempt expires, and another control-plane replica starts a new attempt.
- **PostgreSQL Outage**: Running attempts continue. New scheduled runs are refused with `503` `scheduling_unavailable`.

Delivery of scheduled runs is at least once. See [Request Lifecycle](request-lifecycle.md#pipeline-run-path).

## Design Principles

1. **Declarative Configuration**: Models, pipelines and infrastructure defined in YAML, checked as a whole before anything runs, assembled with Helm.
2. **Separation of Concerns**: Components (Python), Models and Pipelines (catalog YAML), Infrastructure (K8s). The control plane never imports Ray.
3. **Elastic Scaling**: Scale to zero when idle, scale up on demand.
4. **Developer Experience**: A model is a YAML file with no serving code, and `uv run pytest tests/catalog` checks it locally. See [Development Setup](../guides/development.md).

## Metrics & Debugging

Common commands:

```bash
kubectl get pods -n <namespace>
kubectl top pods -n <namespace>
kubectl logs -n <namespace> <pod-name>
kubectl describe rayservice <release> -n <namespace>
kubectl logs -n <namespace> deployment/<release>-control-plane
```

Ray can export Prometheus metrics (when metrics collection/export is enabled):

- Request latency
- Request throughput
- Replica count
- Resource usage

## Next Steps

- [Request lifecycle](request-lifecycle.md)
- [EMPAIA integration](empaia.md)
- [Deployment guide](../guides/deployment-guide.md)
- [Configuration reference](../guides/configuration-reference.md)
- [Adding new models](../guides/adding-models.md)
