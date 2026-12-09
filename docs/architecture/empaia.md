# EMPAIA Integration

EMPAIA is a platform that runs pathology apps on slides and shows their results in a viewer. This page explains how a pipeline becomes an EMPAIA app, how the app is registered, and how one job runs. Terms are in the [Glossary](../glossary.md#empaia).

## What the Provider Is

EMPAIA is a [provider](overview.md#core-concepts-hierarchy): it decides where a run's inputs come from and where its result goes. Otherwise an EMPAIA job is a scheduled execution like any other, on the same runner and models and under the same capacity limits.

The provider adds to the control plane:

- **Routes** under `/v1/empaia`, which EMPAIA's Job Execution Service (JES) calls to start, poll and cancel a job.
- **A scheduler adapter**, which admits a job and finishes it: publishes the result or reports the failure.
- **Background registration**, which keeps the installation's apps and preprocessing triggers in line with the deployed catalog.

To the pipeline runner it adds input access. No container runs per job: Model Service talks to the App Service with the job's own token.

## From `providers.empaia` to an App

A pipeline is offered in EMPAIA when its file has a `providers.empaia` block. [Adding New Pipelines](../guides/adding-pipelines.md#offer-it-in-empaia) describes the keys. This is the block of `catalog/pipelines/prostate-heatmap.yaml`, without its `viewer` settings:

```yaml
providers:
  empaia:
    name: Prostate cancer heatmap
    name_short: ProstHM
    description: Classifies prostate tissue and shows the scores as a heatmap over the slide.
    modes:
      standalone:
      preprocessing:
        triggers:
          - {tissue: PROSTATE, stain: H_AND_E}
    inputs:
      region_of_interest: {type: collection, items: polygon}
    outputs:
      heatmap: {type: continuous_pixelmap}
```

One pipeline becomes one app. Its description, the EAD, is generated from the block and the pipeline and validated against the EAD v3 schema. Registering the same pipeline again replaces its app, and renaming a pipeline makes a new app.

**Image.** Instead of a container image the app names `http::<target>/pipelines/<pipeline id>`, where `<target>` is this deployment's name among JES's HTTP targets (`empaia.marketplace.jesTarget`). The target's URL in JES (its `JES_HTTP_TARGETS` setting) must be `http://<release>-control-plane.<namespace>.svc.cluster.local:8080/v1/empaia`. That entry is part of the EMPAIA installation, not of this chart.

## Registration

With a marketplace configured (`empaia.marketplace.url`), the control plane registers the apps itself, in the background. One pass does three things:

1. **Register** every app of the deployed catalog with its EAD, image and global configuration.
2. **Align the preprocessing triggers**, when a Medical Data Service is configured (`empaia.marketplace.mdsUrl`). The control plane creates a trigger for each `{tissue, stain}` an app lists, marked with the creator ID `model-service:<jesTarget>`, and deletes those it created that no app lists any more. It never touches a trigger someone else created, and adds none where someone else's already covers the pair.
3. **Retire** the apps it owns that no deployed pipeline has any more: those whose namespace starts with `org.empaia.rationai.` and whose image starts with `http::<jesTarget>/`.

A pass runs at control-plane start and whenever the set of apps changes, so a change to `providers.empaia` takes effect with a `helm upgrade` alone. A failed pass is retried every 60 seconds. A reloaded catalog whose apps fail validation keeps the previous apps registered.

Two deployments that share one EMPAIA installation need different `jesTarget` values, or each retires the other's apps.

!!! note
    Registration posts to the routes of the marketplace mock that EMPAIA test installations run (`/v1/custom-mock/portal-apps`). A production marketplace lists apps through its portal's review instead.

## One Job

```text
+--------------------------------------------------------------------+
|                  User (viewer) or EMPAIA (trigger)                 |
|                         start a job of the app                     |
+-------------------------------+------------------------------------+
                                |
                                v
+--------------------------------------------------------------------+
|                    Job Execution Service (JES)                     |
+-------------------------------+------------------------------------+
                                | POST /v1/empaia/pipelines/{id}
                                | (app_api, job_id, access_token)
                                v
+--------------------------------------------------------------------+
|                    Control Plane (/v1/empaia)                      |
|                                                                    |
|  +---------------------------+  read configuration, mode,          |
|  | Submission                |---------------------> App Service   |
|  | (admit the execution)     |  parameters, inputs                 |
|  +-------------+-------------+                                     |
|                | 202, Location /v1/empaia/executions/{execution}   |
|                |  (JES polls GET .../executions/{execution})       |
|                v                                                   |
|  +---------------------------+                                     |
|  | Scheduler Worker          |                                     |
|  +-------------+-------------+                                     |
+----------------+---------------------------------------------------+
                 | run the resolved pipeline
                 v
+--------------------------------------------------------------------+
|  Pipeline Runner: locate the slide, read drawn shapes, report      |
|  progress (App Service); write the output in the job's workspace   |
+----------------+---------------------------------------------------+
                 | result
                 v
+--------------------------------------------------------------------+
|  Control Plane: publish the output to the App Service, then        |
|  finalize the job                                                  |
+--------------------------------------------------------------------+
```

### Submission

JES posts three fields:

```json
{"app_api": "<App Service URL>", "job_id": "<job>", "access_token": "<job token>"}
```

Before anything is stored, the adapter:

1. refuses an `app_api` that is not equal to, or below, a URL listed in `empaia.apiUrls`;
2. refuses a pipeline that is not deployed or has no `providers.empaia`;
3. asks the App Service for the job's configuration, mode, standalone parameters and optional inputs.

A parameter value the pipeline does not accept refuses the job with 422. Submission is idempotent per App Service URL and job ID. The job token is stored encrypted with the execution and dropped when its work has ended.

### Routes

- `POST /v1/empaia/pipelines/{pipeline_id}` starts a job: 202 when new, 200 on a repeat, both with `Location`; 404 `unknown_pipeline`, 409 `schedule_conflict`, 422 `invalid_request`, 503 `scheduling_unavailable`.
- `GET /v1/empaia/executions/{execution_id}` polls: `{"status": …, "message": …}`.
- `DELETE /v1/empaia/executions/{execution_id}` cancels and answers the status after cancelling.

`status` is an execution status. A failed or cancelled execution is reported as `running` until the App Service has been told, because JES ends the job as soon as it sees a final status.

### Modes and Priority

- `standalone`: started by a user in the viewer, who draws the region and fills in the listed parameters. The job has every input. High priority.
- `preprocessing`: started by EMPAIA for a new slide that matches a trigger. The job has the slide only. Normal priority.

The scheduler claims high-priority executions first. An optional input is taken when the job has it, so one pipeline with an optional `region_of_interest` serves both modes.

### Parameters

A job's value of a pipeline parameter is, later entries winning:

1. the pipeline's `default`;
2. the app's configuration in the installation (global and customer sections), for keys that are parameters of the pipeline;
3. in standalone mode, the value the user entered, for the parameters listed under `modes.standalone.parameters`.

Other configuration keys are ignored and logged.

### Inputs

The runner makes each input a local file through its converter, in a workspace of its own for the attempt.

Shapes are in level-0 pixels of the slide.

### Slides

Model Service does not download slides. The `wsi` converter links the slide service's file into the workspace, so the deployment mounts the installation's slide volume read-only at the path the slide service uses (`empaia.slideVolume`), in the control plane and in the workers.

These are refused:

- a slide for which the slide service gives no path;
- a path that, with links resolved, lies outside the slide volume's mount path;
- a MIRAX slide whose data directory is a symbolic link.

A path that does not exist in the runner's pod is a retryable failure.

### Outputs

When the run has succeeded, the control plane publishes its output file through the publisher recorded at admission:

- `continuous_pixelmap` publishes a one-channel score grid as a pixelmap on the slide. The pixelmap's range is [0, 1] and the publisher clips scores to it, so the grid should hold probabilities, not logits.
- `primitive` publishes a `value` file as one `bool`, `integer`, `float` or `string`.

Other value types have no publisher, so a pipeline whose output is an embedding table, regions or a multi-channel score grid cannot be offered in EMPAIA. Publishing a new EAD type means writing a publisher ([Writing Components](../guides/writing-components.md#empaia-converters-and-publishers)).

Publication first reads and checks the file, then writes, and last finalizes the job and removes its workspace.

## Failure Behaviour

**A job that cannot be admitted** is refused at submission: 422 for a request that will never work, and 503 `scheduling_unavailable` with the message "EMPAIA AppService is temporarily unavailable" when the App Service does not answer or answers 429 or 5xx, so JES can try again.

**A run that fails** is retried like any execution. When it fails for good or is cancelled, the control plane removes the job's workspace and reports the failure to the App Service, in at most 255 characters.

**A publication that fails** is retried only when the App Service answered 429; otherwise the execution fails with `empaia_finish_failed` or `provider_finish_outcome_unknown`, see [Troubleshooting](../guides/troubleshooting.md#empaia-jobs).

**Deadlines.** The execution's deadline never lies beyond the job token's expiry, since reporting a failure needs the token.

## Enabling EMPAIA

Turning EMPAIA on is a step of the [Deployment Guide](../guides/deployment-guide.md#enable-empaia-optional), every key is in the [Configuration Reference](../guides/configuration-reference.md#7-empaia-settings), and symptoms and fixes are in [Troubleshooting](../guides/troubleshooting.md#empaia-jobs).

## Related Guides

- [Adding New Pipelines](../guides/adding-pipelines.md#offer-it-in-empaia)
- [Writing Components](../guides/writing-components.md#empaia-converters-and-publishers)
- [Request Lifecycle](request-lifecycle.md)
- [Deployment Guide](../guides/deployment-guide.md)
