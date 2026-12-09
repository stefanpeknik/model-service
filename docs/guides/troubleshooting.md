# Troubleshooting

This page lists the most common issues when deploying and running models in Model Service (Ray Serve on KubeRay, with the control plane in front).

## Quick Triage Checklist

Start here before digging deeper:

Use your release name from the Helm install (preferably a dedicated test release) as `<release>` in the commands below.

```bash
kubectl get rayservice -n <namespace>
kubectl describe rayservice <release> -n <namespace>
kubectl get pods -n <namespace>
```

Then inspect logs:

```bash
kubectl logs -n <namespace> -l ray.io/node-type=head --tail=200
kubectl logs -n <namespace> -l ray.io/node-type=worker --tail=200
kubectl logs -n <namespace> deployment/<release>-control-plane --tail=200
```

Then ask the control plane:

```bash
kubectl port-forward -n <namespace> svc/<release>-control-plane 8080:8080

curl localhost:8080/healthz              # 200 {"status":"ok"}
curl localhost:8080/readyz               # 200: PostgreSQL answers
curl localhost:8080/healthz/catalog      # 200 {"status":"loaded","error":null}
curl localhost:8080/healthz/deployments  # 200 {"status":"ready","missing_routes":[]}
```

A failed execution says why in its `error.code` and `error.message`. The control plane and the pipeline runner log JSON lines that name the `execution_id`; the runner and the model replicas log to the stdout of their worker pod.

## Check Cluster Events

If a server request is **timing out** or you see resources exhausted, the cluster's events and node/pod status often explain the root cause. Read them with `kubectl` or your cluster's web console:

```bash
kubectl get events -n <namespace> --sort-by=.lastTimestamp
kubectl get rayservice <release> -n <namespace> -o yaml
```

Look for events, node capacity, and pod scheduling failures — these are frequently the reason Serve endpoints drop or time out.

Example:
```yaml
virchow2:
        serveDeploymentStatuses:
          Model:
            message: >-
              Deployment 'Model' in application 'virchow2' has 1 replicas
              that have taken more than 30s to be scheduled. This may be due to
              waiting for the cluster to auto-scale or for a runtime environment
              to be installed. Resources required for each replica: {"CPU": 4.0,
              "GPU": 1.0, "memory": 8589934592}, total resources available:
              {"memory": 4294967296.0}. Use `ray status` for more details.
            status: UPSCALING
        status: RUNNING
```
There are no resources available to create a worker (4 CPUs, 1 GPU and 8GB memory) so the deployment is stuck in `UPSCALING` until the resources are available.
## RayService Shows `DEPLOY_FAILED`

### What it usually means

Ray Serve could not start the application or deployment. The root cause is typically visible in the Ray Serve controller logs. The control plane then answers 503 `missing_applications` on `GET /healthz/deployments`, naming the missing route.

### What to do

1. Describe the RayService for events:

```bash
kubectl describe rayservice <release> -n <namespace>
```

2. Open the Ray dashboard (helps with Serve deployment errors):

```bash
kubectl port-forward -n <namespace> svc/<release>-head-svc 8265:8265
```

Visit `http://localhost:8265`.

3. Look for Python import errors / invalid model files:

```bash
kubectl logs -n <namespace> -l ray.io/node-type=worker --tail=500
```

## ImportError / ModuleNotFoundError

### Symptoms

- Serve deployment fails immediately.
- Logs show `ModuleNotFoundError: No module named ...`, or a model file names a component that does not exist.

### Causes

- The worker runs an image built from older code than the catalog needs.
- A GPU worker group runs `rayImage` instead of `rayGpuImage`, or the other way round.
- A dependency is missing from the extras the image installs.

### Fix

- Build the images from the commit you deploy and set all three tags ([Deployment Guide](deployment-guide.md#step-1-prepare-the-model-file-and-the-images)).
- Add missing dependencies to the matching extra in `pyproject.toml` (`models`, `pipeline-runner`, `cpu` or `gpu`) and rebuild. The Ray images import every app at build time, so a missing import fails the build.

## Worker Crashes (OOMKilled)

### Symptoms

- Pods in `kubectl get pods` show status `OOMKilled` or high restart counts.
- `kubectl describe pod ...` shows "Last State: Terminated (Reason: OOMKilled)".
- Ray Dashboard shows unexpected actor deaths.
- Runs fail with `model_failed` or `run_outcome_unknown` in bursts.

### Causes

- The model loaded into memory + the input batch size exceeds the container's memory limit.
- **Physical vs Logical Mismatch**: Ray was told the replica needs 2GB, so it scheduled it on a node, but the actual Python process used 4GB, causing Kubernetes to kill it.
- The control plane passes its 512 MiB default limit. With EMPAIA it builds the pixelmap from each score grid.

### Fix

You must increase **both** the Ray logical allocation and the Kubernetes physical limit.

1. Increase `resources.memory_gib` in the model file or its patch (Software limit):

   ```yaml
   resources: {memory_gib: 4}
   ```

   For the pipeline runner, raise `pipelineRunner.deployment.ray_actor_options.memory`.

2. Increase Kubernetes container limits (Hardware limit):
   Ensure the worker files in `deploy/helm/environments/<environment>/workers/` provide **more** memory than the sum of all replicas on that node plus overhead (~30%).

   ```yaml
   resources:
     limits:
       memory: "6Gi" # Must cover the 4GB replica + Ray overhead
   ```

3. For the control plane, raise `controlPlane.resources`.

## Autoscaling Not Working (Replicas Don’t Change)

### Serve replicas not scaling

Check the model's `serving` block (defaults: 0 to 4 replicas):

```yaml
serving:
  min_replicas: 0
  max_replicas: 4
  target_ongoing_requests: 32
```

Also note:

- Scale up/down is not instantaneous (delays and smoothing apply).
- If traffic is low, you may stay at `min_replicas`.
- With `min_replicas: 0`, the first request starts a worker pod, downloads the weights and, with TensorRT, builds the engine. Meanwhile a scheduled run is requeued without spending an attempt, and a synchronous run answers 429 `pipeline_runner_backpressure`.
- If the replica can never be placed, the execution fails with `execution_deadline_exceeded`. Read the message in the RayService status. Do not raise `controlPlane.maximumBackoffSeconds` to give it time.

### Worker pods not scaling

Worker pod scaling requires cluster autoscaling, which the chart enables in `templates/rayservice.yaml`:

```yaml
rayClusterConfig:
  enableInTreeAutoscaling: true
  autoscalerOptions:
    idleTimeoutSeconds: 60
```

Also ensure `minReplicas`/`maxReplicas` in the worker files allow scaling, and that every CPU worker group advertises the CPU marker resource (`cpuWorkerResource`). The pipeline runner and models without a GPU wait for a worker that advertises it.

## Not Enough CPU / Memory (Pods Pending)

### Symptoms

- Pods stay in `Pending`.
- Events mention `Insufficient cpu` or `Insufficient memory`.

### Fix

1.  **Check Physical vs Logical**:
    - _Physical_: Can K8s schedule the pod? `kubectl describe pod` will show if nodes are full or a namespace quota is reached. During a Ray image or worker file change, two Ray clusters count against it.
    - _Logical_: Can Ray schedule the replica? Check `ray status` or the dashboard. Ray might say "0/X CPUs available" even if the pod exists, because other replicas consumed the slots. CPU-only models and the pipeline runner share the CPU workers.

2.  **Adjust Resources**:
    - Reduce per-replica requirements (`resources.cpus`, `resources.memory_gib` in the model file).
    - Increase cluster capacity (`maxReplicas`) or per-worker limits in the worker files.

Inspect pod scheduling events:

```bash
kubectl describe pod <pod-name> -n <namespace>
```

A worker pod `Evicted` over `ephemeral-storage` or an `emptyDir` limit means stitched maps outgrew `tmpDir.size` or the pod's `ephemeral-storage` limit. Raise both ([Deployment Guide](deployment-guide.md#local-disk-for-stitched-maps)).

## MLflow / Artifact Download Problems

### Symptoms

- `mlflow.artifacts.download_artifacts` fails.
- `<uri> has sha256 <hex>, but the model pins <hex>`.
- An authorization error from the Hugging Face Hub.
- Timeouts during replica initialization.

### Fix

- Ensure `MLFLOW_TRACKING_URI` is set and reachable from the cluster.
- Ensure the cluster has network access (proxy settings in the worker files if needed).
- Verify the `loader.uri` exists and permissions are correct. Where the server asks for credentials, give the worker `MLFLOW_TRACKING_USERNAME` and `MLFLOW_TRACKING_PASSWORD` from the Secret `<release>-mlflow`.
- For a checksum error, pin the new `loader.sha256` or point the URI at the original artifact.
- For a gated Hugging Face repository, set `secrets.huggingface.token` from an account that accepted the model's terms, and give the worker `HF_TOKEN`.

In the environment's `values.yaml` the tracking server is set for every model:

```yaml
modelSettings:
  env:
    MLFLOW_TRACKING_URI: http://<mlflow-server>:5000
```

## Code Updates Not Applying (Image Tag)

### Symptoms

- You changed code under `src/`, built and pushed the images, and ran `helm upgrade`, but Ray keeps deploying the old logic or throws errors that were already fixed.

### Cause

The images were pushed under a tag the nodes already have. With `pullPolicy: IfNotPresent` Kubernetes does not pull it again, and an unchanged tag does not change the RayService spec, so KubeRay starts no new Ray cluster.

### Fix

Push each build under a new tag (for example the short commit hash) and set it in `rayImage.tag`, `rayGpuImage.tag` and `controlPlane.image.tag`. During the next Helm deployment, KubeRay brings up a Ray cluster with the new images and removes the old one once it serves.

## Large ONNX Model Export (>2GB)

### Problem

When exporting a large PyTorch model (>2GB) to ONNX, the resulting file is split into multiple parts: a `.onnx` graph file plus external weight files (`.bin` or `.pb`). The `onnx` runtime opens the single file the loader downloads, so the external weight files are missing.

### Merge into a single ONNX file

Load the model with external data and save it back as a single unified file:

```python
import onnx

model = onnx.load("model-with-external-data.onnx", load_external_data=True)
onnx.save_model(
    model,
    "merged-unified-model.onnx",
    save_as_external_data=False,
    size_threshold=0,  # Force everything into one file
)
```

Then upload `merged-unified-model.onnx` to MLflow. Your server needs enough RAM during the merge operation.

## Control Plane Not Ready

### Symptoms

- `GET /healthz` answers 503 `worker stopped` or `catalog watcher stopped`, and Kubernetes restarts the pod.
- `GET /readyz` answers 503 `scheduling_unavailable`.
- `GET /healthz/catalog` answers 503 `{"status":"reload_failed","error":"…"}`, or the control plane exits at start and restarts in a loop.
- `GET /healthz/deployments` answers 503 `unreachable` or `missing_applications`.

### Causes

- `scheduling_unavailable`: PostgreSQL does not answer.
- `reload_failed`: A model or pipeline file, or an environment patch, is invalid. The previous catalog keeps serving. On the cluster the error names `catalog.json`, the merged catalog Helm renders; `uv run pytest tests/catalog` names the file and the patch.
- `unreachable`: Ray Serve does not answer at `controlPlane.rayServeOrigin` or the derived `<release>-serve-svc` address.
- `missing_applications`: Serve lacks the route of a model or of the pipeline runner (`/pipelines`). Right after an upgrade this passes; if it lasts, see [RayService Shows `DEPLOY_FAILED`](#rayservice-shows-deploy_failed).

### Fix

- Check the `<release>-postgres` pod and its claim.
- Correct the file `uv run pytest tests/catalog` names, then `helm upgrade` again. Each control-plane pod reloads within a minute or so and logs `model catalog reloaded: …`.
- If `helm upgrade` itself stops, it names the value to set. `secrets.database.password differs from the one in Secret <release>-db` means: remove it from `secrets.yaml` (likewise `providerContextKey`).

## Runs Refused

### Symptoms

- `POST /v1/pipelines/{id}/run` or `/schedule` answers 422, 429 or 503.

### Causes

- 422 `shared-storage root is not allowed on this server`, `is unavailable` or `must be a directory`: The root is not within `sharedStorageRoots`, or not mounted in the pod that checked it.
- 429 `pipeline_runner_backpressure`: The runner or a model had no replica or no capacity. Nothing ran.
- 503 `pipeline_runner_unavailable`: The connection to the runner broke. The run may have happened.
- 503 `scheduling_unavailable`: PostgreSQL does not answer, or for an EMPAIA job, the App Service does not.

### Fix

- List the root in `sharedStorageRoots`, and mount the shared volume at the same path in the control plane and in every worker.
- After a 429, retry after `Retry-After`, or use `/schedule`, which waits. To take more runs at once, raise the runner's `max_ongoing_requests`, `max_queued_requests` or `max_replicas`.
- After a 503 `pipeline_runner_unavailable`, check for the output file, then retry.

## A Run or Execution Failed

### Symptoms

- A synchronous run answers an [error envelope](http-api.md#errors), or a failed execution carries a code in `error.code`.

### Causes

- `model_failed` (retried): Three model calls in a row failed, or the model's `describe()` could not be reached. Usually an out-of-memory kill or a crashed replica.
- `model_contract_mismatch` (retried): The replica runs another model file or other weights than the execution was admitted with. During a rollout this passes; it lasts for executions admitted before a change of the model's digest.
- `invalid_model_output` (not retried): A tile's output broke the model's `output:` declaration. The replica logs `<id> returned <what>. Hint: <fix>`.
- `input_unavailable`: The provider could not supply an input. EMPAIA jobs only.
- `run_deadline_exceeded`, `execution_deadline_exceeded`: The run or the execution ran out of time, most often waiting for a model that never became ready.
- `run_internal_error`: An exception in a component or the runner.
- `run_outcome_unknown` (retried): The connection to the runner broke after the run was sent, typically when a worker pod is replaced.
- `processing_attempts_exhausted`, `provider_finish_attempts_exhausted`: Attempts or deliveries were abandoned too often because their control-plane pod died or lost its lease.
- `invalid_run_request`: The runner refused the stored request: an input file is gone, or the root is not mounted or not allowed on the worker.
- `output_unavailable`: The control plane could not move the output to `output_path`.
- `protected_context_unreadable`: `PROVIDER_CONTEXT_KEY` is not the key the provider credentials were stored with.

### Fix

- `model_failed`: Read the model replica's log, see [Worker Crashes (OOMKilled)](#worker-crashes-oomkilled).
- `model_contract_mismatch`: Wait until `GET /<model-id>/describe` on Ray Serve reports the digest `GET /v1/models/<model-id>` shows. Cancel and resubmit executions admitted before the change, and next time drain the queue first ([Deployment Guide](deployment-guide.md#releases-that-break-executions-in-flight)).
- `invalid_model_output`: Correct the model file as the hint says. Logits where probabilities are declared need `sigmoid` or `softmax` in `post:`.
- Deadlines: Give the run a later `deadline_at`, or check [Autoscaling Not Working](#autoscaling-not-working-replicas-dont-change).
- `run_internal_error`: The runner's log has the traceback under the same `execution_id`.
- `processing_attempts_exhausted`: Look for control-plane restarts and database outages.
- `output_unavailable`: Check that the control plane mounts the shared volume read-write at the same path as the workers.
- `protected_context_unreadable`: Restore the Secret `<release>-db`.

## EMPAIA Jobs

### Symptoms

- The app does not appear in the installation, or does not change after a catalog change.
- The Job Execution Service gets a 422 or 503 when it submits a job, or a job fails with a message that names EMPAIA.

### Causes

- Registration is off (`empaia.marketplace.url` empty), or the control plane logs `EMPAIA app registration failed N time(s), retrying in 60 s: …`.
- The log says `EMPAIA apps of the reloaded catalog are invalid, the previous ones stay: …`: A pipeline's generated app description or viewer configuration fails its schema.
- 422 `EMPAIA api_url is not an allowed AppService`: The job's App Service URL is not in `empaia.apiUrls`.
- 422 `pipeline '<id>' is not offered in EMPAIA`: An earlier app points at a pipeline that is not deployed or has no `providers.empaia`.
- 503 `scheduling_unavailable` with the message `EMPAIA AppService is temporarily unavailable`: The control plane cannot reach the App Service.
- `EMPAIA slide is not on the slide volume model-service reads`, or `EMPAIA input is unavailable on shared storage`: The slide's path is outside `EMPAIA_SLIDE_ROOT` or missing in the pod.
- `empaia_finish_failed`: Publishing the result failed, for example `EMPAIA rejected the job credential`.

### Fix

- Registration failing from the third time on is a setting: check the marketplace URL, the organization ID and the client credentials.
- Fix the pipeline's `providers.empaia`, usually its `viewer` block.
- List the App Service URL exactly as the installation hands it to jobs.
- Check the App Service URL resolves from the control-plane pod. Short host names need `empaia.dnsSearches`.
- Mount the slide claim with `empaia.slideVolume` at the slide service's path, in the control plane and every worker file.
- For `empaia_finish_failed`, read the control plane's log for that `execution_id`. The publication is not repeated, so a partly written pixelmap can remain in EMPAIA.

Background is in [EMPAIA Integration](../architecture/empaia.md).

## A Replica Fails at Start

### Symptoms

- The RayService status shows a model's deployment as failed or restarting, and the replica's log shows why.

### Causes

- A download error: see [MLflow / Artifact Download Problems](#mlflow-artifact-download-problems).
- `No space left on device` under the cache root or `HF_HOME`: A cache claim is full.
- The `runtime_env` setup times out.
- A model without the cache mounts on its worker caches to the container's filesystem and fills it.

### Fix

- Delete unused cache folders ([Deployment Guide](deployment-guide.md#the-caches-only-grow)), or enlarge the claim.
- Raise `modelSettings.setupTimeoutSeconds`.
- Mount `<release>-trt-cache` and `<release>-hf-cache` in every worker group that runs models.

A TensorRT build that takes many minutes is not an error: the first start after a digest change builds the engine again. Afterwards check `GET /<model-id>/describe`: a GPU model that lists only `CPUExecutionProvider` runs on a worker without the GPU image or without a GPU.

## Ray Pods Crash Creating Threads

### Symptoms

- The Ray head or a worker crashes at start, and its log says a thread could not be created.

### Cause

Ray sizes its thread pools to the node's CPUs, not the pod's. On a large node this can exceed the cluster's process limit per pod.

### Fix

The chart caps the pools (`rayThreadEnv` in `templates/_helpers.tpl`, and the head's GCS settings in `templates/rayservice.yaml`). Lower the values there if your nodes are larger. Every worker file must include `model-service.rayEnv`.

## Generated Files Are Stale

### Symptoms

- `uv run pytest tests/test_generated.py` fails.

### Fix

A component, a value type or a catalog file changed. Run `PYTHONPATH=src uv run tools/generate.py` and commit what it writes.

## Helpful Commands

```bash
# list Serve and RayService resources
kubectl get rayservice -n <namespace>
kubectl get svc -n <namespace>

# see all Ray pods
kubectl get pods -n <namespace> -l ray.io/is-ray-node=yes

# what one model runs: digest, weights_revision, execution_providers
kubectl port-forward -n <namespace> svc/<release>-serve-svc 8000:8000
curl localhost:8000/<model-id>/describe

# one execution
curl localhost:8080/v1/executions/<execution-id>

# check the catalog
uv run pytest tests/catalog
```

## Related Guides

- [Deployment Guide](deployment-guide.md)
- [Adding New Models](adding-models.md)
- [Configuration Reference](configuration-reference.md)
- [Optimization Guide](optimization-guide.md)
- [HTTP API](http-api.md)
- [Architecture Overview](../architecture/overview.md)
