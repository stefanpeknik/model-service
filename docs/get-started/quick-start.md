# Quick Start

In this tutorial, you will deploy your first model to a Kubernetes cluster.

You will learn:

- How to get the project code.
- How to review and apply the Helm configuration.
- How to verify the deployment status.
- How to send requests to your running model and pipeline.

## Prerequisites

Before you begin, ensure you have the following:

- Access to a Kubernetes cluster with the **KubeRay operator** installed. If you do not have KubeRay installed, follow the [Installation Guide](https://docs.ray.io/en/latest/cluster/kubernetes/getting-started/kuberay-operator-installation.html).
- The `kubectl` and `helm` command-line tools configured to communicate with your cluster.
- Model Service images in a registry the cluster can pull from. The [Deployment Guide](../guides/deployment-guide.md#step-1-prepare-the-model-file-and-the-images) shows how to build them.
- Basic familiarity with Kubernetes concepts such as pods and namespaces.

Some values below depend on your environment: the registry and images, the release name and namespace, the MLflow server, the shared storage the control plane mounts, the roots a run may name on it, and how slides get onto it. If someone else runs the cluster, get them from that person.

---

## Step 1: Get the code

Open your terminal and clone the repository:

```bash
git clone https://github.com/RationAI/model-service.git
cd model-service
```

---
## Step 2: Add your model code
If you want to deploy your own model, start by adding a model file to `catalog/models/`. Follow the [Adding New Models](../guides/adding-models.md) guide for a step-by-step walkthrough of this process. To run the model over whole slides, add a pipeline file to `catalog/pipelines/` as described in [Adding New Pipelines](../guides/adding-pipelines.md).

## Step 3: Review the Configuration

In Model Service, configurations are managed using **Helm**. The chart lives in `deploy/helm/`, and everything specific to one cluster lives in an environment folder, `deploy/helm/environments/<environment>/`: a `values.yaml`, a `secrets.yaml` and one file per Ray worker group in `workers/`.

Applications are not listed by hand. Every file in `catalog/models/` becomes one Ray Serve application, and every file in `catalog/pipelines/` one pipeline. The environment's `values.yaml` picks which of them to deploy:

```yaml
environment: my-cluster
models: ["*"]
pipelines: [virchow2-embeddings]
workers: [cpu, gpu]
# ...
```

**Let's break down the configuration:**

- `environment`: The folder under `deploy/helm/environments/` this release uses.
- `models`, `pipelines`: `["*"]` for every catalog file, or a list of IDs.
- `workers`: File names in the environment's `workers/` folder, one per Ray worker group.
- The rest of the file sets the images, the storage and the control plane. `secrets.yaml` holds the Hugging Face token and, where needed, MLflow credentials. Virchow2 is gated on Hugging Face: the token's account must have accepted its terms.

The folders already under `deploy/helm/environments/` are examples for other clusters. Create your own as described in the [Deployment Guide](../guides/deployment-guide.md#step-2-create-or-update-the-environment).

---

## Step 4: Deploy the service

To deploy the service, run Helm:

```bash
helm upgrade --install <release> deploy/helm -n <namespace> \
  -f deploy/helm/environments/<environment>/values.yaml \
  -f deploy/helm/environments/<environment>/secrets.yaml
```

Use a dedicated test release name (for example `model-service-<test>`) so test actions do not affect the main deployment.

This command automates the deployment process by compiling your Helm templates and applying the final manifest to the Kubernetes cluster. Besides the RayService, it creates the control plane and its PostgreSQL database.

The code runs from the images. A changed model or pipeline file needs only this command; a change under `src/` needs new images first.

---

## Step 5: Monitor the deployment

Deploying models takes time as the cluster downloads images and starts worker pods.

Check the overall status of your RayService:

```bash
kubectl get rayservice <release> -n <namespace>
```

Check the status of the individual pods:

```bash
kubectl get pods -n <namespace>
```

If the pods fail to start, you can inspect the details for troubleshooting:

```bash
kubectl describe rayservice <release> -n <namespace>
```

### Note: Using the Ray Dashboard

Ray provides a dashboard for visual monitoring. To access it, forward the port to your local machine:

```bash
kubectl port-forward -n <namespace> svc/<release>-head-svc 8265:8265
```

Open a web browser and navigate to `http://127.0.0.1:8265`. Your models are ready when their Serve applications display a **RUNNING** status.

---

## Step 6: Send a request

To communicate with the model from your local machine, forward the Serve port:

```bash
kubectl port-forward -n <namespace> svc/<release>-serve-svc 8000:8000
```

You can now send HTTP requests to `http://localhost:8000/virchow2/`. [Request Format](../available-models.md#request-format) describes the route. Virchow2 needs a GPU worker, and the first request starts a replica, which can take minutes.

Whole slides go through a pipeline, which the control plane schedules. Forward its port:

```bash
kubectl port-forward -n <namespace> svc/<release>-control-plane 8080:8080
```

Schedule one run of `virchow2-embeddings` on a slide on the shared volume, below a root listed in `sharedStorageRoots`:

```bash
curl -X POST http://localhost:8080/v1/pipelines/virchow2-embeddings/schedule \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: $(uuidgen)" \
  -d '{
        "inputs": {"slide": {"kind": "shared_path", "path": "slides/a.mrxs"}},
        "input_access": {"kind": "shared_storage", "state": {"root": "/mnt/data"}},
        "output_path": "out/a-embeddings.h5"
      }'
```

The answer is `202 Accepted` with the new execution. Poll it with its `id` until `status` is `succeeded`; the embeddings are then at `/mnt/data/out/a-embeddings.h5`:

```bash
curl http://localhost:8080/v1/executions/<execution-id>
```

`/mnt/data` is the shared storage as the control plane mounts it, not a folder on your machine; read the output from wherever you mount that storage, see [Schedule a Run](../guides/http-api.md#step-2-schedule-a-run). The [HTTP API](../guides/http-api.md) guide covers the other routes, the output formats and the error codes.

---

## Step 7: Clean up

When you are finished, delete the deployment to free up cluster resources:

```bash
helm uninstall <release> -n <namespace>
```

This removes only your selected `<release>` test deployment. Its volume claims and the Secret `<release>-db` stay, so a later install under the same name finds the old database. Delete them by hand when you no longer need them.

---

## Related Guides

- To deploy your own model, see [Adding New Models](../guides/adding-models.md).
- To run a model over whole slides, see [Adding New Pipelines](../guides/adding-pipelines.md).
- To configure scaling or memory settings, read the [Configuration Reference](../guides/configuration-reference.md).
- For a comprehensive walkthrough of a production deployment, see the [Deployment Guide](../guides/deployment-guide.md).
- To understand the internal architecture, explore the [Architecture Overview](../architecture/overview.md).
