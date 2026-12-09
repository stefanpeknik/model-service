# EMPAIA Integration

EMPAIA is a platform that runs pathology apps on slides and shows their results in a viewer. This page explains how a pipeline becomes an EMPAIA app, how the app is registered, and how one job runs. Terms are in the [Glossary](../glossary.md#empaia).

## What the Provider Is

EMPAIA is a [provider](overview.md#core-concepts-hierarchy): it decides where a run's inputs come from and where its result goes. Otherwise an EMPAIA job is a scheduled execution like any other, on the same runner and models and under the same capacity limits.

The provider adds to the control plane (`src/model_service/providers/empaia/control_plane.py`):

- **Routes** under `/v1/empaia`, which EMPAIA's Job Execution Service (JES) calls to start, poll and cancel a job.
- **A scheduler adapter**, which admits a job and finishes it: publishes the result or reports the failure.
- **Background registration**, which keeps the installation's apps and preprocessing triggers in line with the deployed catalog.

To the pipeline runner it adds input access (`src/model_service/providers/empaia/runner.py`). No container runs per job: Model Service talks to the App Service with the job's own token.

## From `providers.empaia` to an App

A pipeline is offered in EMPAIA when its file has a `providers.empaia` block. [Adding a Pipeline](../guides/adding-pipelines.md#offer-it-in-empaia) describes the keys. This is the block of `catalog/pipelines/prostate-heatmap.yaml`, without its `viewer` settings:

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

One pipeline becomes one app. Its description, the EAD, is generated from the block and the pipeline (`src/model_service/providers/empaia/ead/apps.py`) and validated against the EAD v3 schema:

- `name`, `name_short`, `description`: the block, plus one sentence per mode
- `namespace`: `org.empaia.rationai.<pipeline id>.v3.0`, with every character of the ID that is not a letter or digit replaced by `_`
- `io`: one entry per input from its [converter](../reference/components.md#converters), one for the output from its publisher, and one primitive per standalone parameter
- `modes`: `standalone` takes every input and the listed parameters; `preprocessing` takes only the required inputs
- `configuration.global`: one key, `aigopath_viewer`, when the block has viewer settings or standalone parameters

**IDs.** The app ID and the portal app ID are UUIDs derived from the namespace. Registering the same pipeline again replaces its app, and renaming a pipeline makes a new app.

**Image.** Instead of a container image the app names `http::<target>/pipelines/<pipeline id>`, where `<target>` is this deployment's name among JES's HTTP targets (`empaia.marketplace.jesTarget`). The target's URL in JES (its `JES_HTTP_TARGETS` setting) must be `http://<release>-control-plane.<namespace>.svc.cluster.local:8080/v1/empaia`. That entry is part of the EMPAIA installation, not of this chart.

### What Is Checked at Load Time

`providers.empaia` is checked when the catalog loads, so a mistake fails `uv run pytest tests/catalog` instead of a job:

- every listed input is an input of the pipeline with a converter, and exactly one is the slide (`wsi`);
- an app with `preprocessing` requires no input but the slide;
- standalone parameters are parameters of the pipeline, each a bool, a number or a string;
- the listed output is the pipeline's `output`, and a publisher accepts its value;
- trigger tags are EMPAIA tissue and stain tags, or `ANY`.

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
2. reads the token's expiry (`exp`) and caps the execution's deadline at it;
3. refuses a pipeline that is not deployed or has no `providers.empaia`;
4. asks the App Service for the job's configuration, mode, standalone parameters and optional inputs;
5. records the output's publisher, so the job finishes the way it was admitted.

A parameter value the pipeline does not accept refuses the job with 422. Submission is idempotent per App Service URL and job ID. The job token is stored encrypted with the execution (`PROVIDER_CONTEXT_KEY`) and dropped when its work has ended.

### Routes

| Route | For | Answers |
| --- | --- | --- |
| `POST /v1/empaia/pipelines/{pipeline_id}` | start a job | 202 new, 200 repeat, with `Location`; 404 `unknown_pipeline`, 409 `schedule_conflict`, 422 `invalid_request`, 503 `scheduling_unavailable` |
| `GET /v1/empaia/executions/{execution_id}` | poll | `{"status": …, "message": …}` |
| `DELETE /v1/empaia/executions/{execution_id}` | cancel | the status after cancelling |

`status` is an execution status. A failed or cancelled execution is reported as `running` until the App Service has been told, because JES ends the job as soon as it sees a final status.

### Modes and Priority

| Mode | Started by | Inputs the job has | Priority |
| --- | --- | --- | --- |
| `standalone` | a user in the viewer, who draws the region and fills in the listed parameters | every input | high |
| `preprocessing` | EMPAIA, for a new slide that matches a trigger | the slide only | normal |

The scheduler claims high-priority executions first. An optional input is taken when the job has it, so one pipeline with an optional `region_of_interest` serves both modes.

### Parameters

A job's value of a pipeline parameter is, later entries winning:

1. the pipeline's `default`;
2. the app's configuration in the installation (global and customer sections), for keys that are parameters of the pipeline;
3. in standalone mode, the value the user entered, for the parameters listed under `modes.standalone.parameters`.

Other configuration keys are ignored and logged.

### Inputs

The runner makes each input a local file through its converter, in a workspace of its own for the attempt:

```text
<EMPAIA_WORKSPACE_ROOT>/<hash of App Service URL and job ID>/<hash of the attempt>/
  inputs/<name>/…
  outputs/…
```

Shapes are in level-0 pixels of the slide.

### Slides

Model Service does not download slides. The `wsi` converter links the slide service's file into the workspace, so the deployment mounts the installation's slide volume read-only at the path the slide service uses (`empaia.slideVolume`), in the control plane and in the workers.

These are refused:

- a slide for which the slide service gives no path;
- a path that, with links resolved, lies outside `EMPAIA_SLIDE_ROOT`;
- a MIRAX slide whose data directory is a symbolic link.

A path that does not exist in the runner's pod is a retryable failure.

### Outputs

When the run has succeeded, the control plane publishes its output file through the publisher recorded at admission:

- `continuous_pixelmap` publishes a one-channel score grid as a pixelmap on the slide. The pixelmap's range is [0, 1] and the publisher clips scores to it, so the grid should hold probabilities, not logits.
- `primitive` publishes a `value` file as one `bool`, `integer`, `float` or `string`.

Other value types have no publisher, so a pipeline whose output is an embedding table, regions or a multi-channel score grid cannot be offered in EMPAIA. Publishing a new EAD type means writing a publisher ([Writing a Component](../guides/writing-components.md#empaia-converters-and-publishers)).

Publication first reads and checks the file, then writes, and last finalizes the job and removes its workspace.

## Failure Behaviour

**A job that cannot be admitted** is refused at submission: 422 for a request that will never work, and 503 `scheduling_unavailable` with the message "EMPAIA AppService is temporarily unavailable" when the App Service does not answer or answers 429 or 5xx, so JES can try again.

**A run that fails** is retried like any execution. When it fails for good or is cancelled, the control plane removes the job's workspace and reports the failure to the App Service, in at most 255 characters.

**A publication that fails** is handled by what the App Service answered:

| Answer to a write | Retried |
| --- | --- |
| 429 | yes, up to `PROVIDER_FINISH_ATTEMPTS` |
| 5xx, a connection error or a timeout | no: the write may have been applied |
| 401 or 403 | no |
| another 4xx, or an unexpected answer | no |

A publication that is not retried fails the execution with `empaia_finish_failed`, and a partly written pixelmap can remain in EMPAIA. A publication interrupted after its first write, for example by a pod restart, fails the execution with `provider_finish_outcome_unknown`.

**Deadlines.** The execution's deadline never lies beyond the job token's expiry, since reporting a failure needs the token.

## Enabling EMPAIA

Turning EMPAIA on is a step of the [Deployment Guide](../guides/deployment-guide.md#enable-empaia-optional), every key is in the [Configuration Reference](../guides/configuration-reference.md#7-empaia-settings), and symptoms and fixes are in [Troubleshooting](../guides/troubleshooting.md#empaia-jobs).

## Related Guides

- [Adding a Pipeline](../guides/adding-pipelines.md#offer-it-in-empaia)
- [Writing a Component](../guides/writing-components.md#empaia-converters-and-publishers)
- [Request Lifecycle](request-lifecycle.md)
- [Deployment Guide](../guides/deployment-guide.md)
