# EMPAIA Integration

EMPAIA is a platform that runs pathology apps on slides and shows their results in a viewer. Model Service can offer a pipeline as an EMPAIA app. This page explains how a pipeline becomes an app, how the app is registered, and how one EMPAIA job runs. Terms are in the [Glossary](../glossary.md#empaia).

## What the Provider Is

EMPAIA is a [provider](overview.md#providers): it decides where a run's inputs come from and where its result goes. Everything else is shared with the HTTP API's callers. An EMPAIA job is a scheduled execution in the same database, it runs the same pipeline on the same runner and models, and it obeys the same capacity limits.

The provider adds three things to the control plane (`src/model_service/providers/empaia/control_plane.py`):

- **Routes** under `/v1/empaia`, which EMPAIA's Job Execution Service (JES) calls to start, poll and cancel a job.
- **A scheduler adapter**, which admits a job (reads its configuration and inputs from the App Service) and finishes it (publishes the result or reports the failure).
- **Background registration**, which keeps the installation's apps and preprocessing triggers in line with the deployed catalog.

To the pipeline runner it adds input access (`src/model_service/providers/empaia/runner.py`): fetching a job's inputs through the App Service.

No container runs per job. JES talks to Model Service over HTTP, and Model Service talks to the App Service the way an app container would, with the job's own token.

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

One pipeline becomes one app. The app's description, the EAD, is generated from the block and the pipeline (`src/model_service/providers/empaia/ead/apps.py`):

- `name`, `name_short`: the block
- `description`: the block's `description`, plus one sentence per mode
- `namespace`: `org.empaia.rationai.<pipeline id>.v3.0`, with every character of the ID that is not a letter or digit replaced by `_`
- `io` entries of inputs: each input's converter (`io_fragment`)
- `io` entry of the output: the output's publisher
- `io` entries of standalone parameters: one primitive per listed parameter, typed by the parameter's schema
- `modes`: `standalone` takes every input and the listed parameters; `preprocessing` takes only the required inputs
- `configuration.global`: one key, `aigopath_viewer`, when the block has viewer settings or standalone parameters

The generated EAD is validated against the EAD v3 schema kept beside the code, and the viewer configuration against the case browser's schema.

**Converters and publishers** are components in `src/components/providers/empaia/`. An input's `type` picks its converter, and the output's `type` together with the value type the pipeline writes picks its publisher. The generated [component reference](../reference/components.md#converters) lists them with their options.

**IDs.** The app ID and the portal app ID are UUIDs derived from the namespace. Registering the same pipeline again therefore replaces its app instead of adding a second one, and renaming a pipeline makes a new app.

**Image.** An EMPAIA app normally names a container image. This one names `http::<target>/pipelines/<pipeline id>`, where `<target>` is this deployment's name among JES's HTTP targets (`empaia.marketplace.jesTarget`, `model-service` by default). The job then arrives as `POST /pipelines/<pipeline id>` below the URL JES holds for that target, and the control plane serves that route under `/v1/empaia`. The target's URL in JES (its `JES_HTTP_TARGETS` setting) must therefore be `http://<release>-control-plane.<namespace>.svc.cluster.local:8080/v1/empaia`. That entry is part of the EMPAIA installation, not of this chart.

### What Is Checked at Load Time

`providers.empaia` is checked when the catalog loads, so a mistake fails `uv run pytest tests/catalog` instead of a job (`src/model_service/providers/empaia/section/resolution.py`):

- every listed input is an input of the pipeline, and each has exactly one converter for its type;
- exactly one input is the slide (`wsi`);
- an app with `preprocessing` requires no input but the slide, because EMPAIA starts such a job with a slide alone;
- standalone parameters are parameters of the pipeline, each a bool, a number or a string, each listed once;
- the listed output is the pipeline's `output`, a publisher takes its value type as the declared EAD type, and the publisher accepts the value (a continuous pixelmap carries one channel);
- viewer settings name only inputs, standalone parameters and the output the app has;
- trigger tags are EMPAIA tissue and stain tags, or `ANY`.

## Registration

With a marketplace configured (`empaia.marketplace.url`), the control plane registers the apps itself (`registration.py`, `triggers.py`). It runs in the background, so the control plane serves while the marketplace is down.

One registration pass does three things in order:

1. **Register** every app of the deployed catalog: post the portal app with its EAD and image, then put its global configuration (the viewer settings).
2. **Align the preprocessing triggers**, when a Medical Data Service is configured (`empaia.marketplace.mdsUrl`). For each `{tissue, stain}` an app lists, a trigger must exist. The control plane creates the missing ones, marked with the creator ID `model-service:<jesTarget>`, and deletes those it created that no app lists any more. It never touches a trigger someone else created, and it does not add one where someone else's already covers the pair, so one slide never starts two jobs.
3. **Retire** the apps it owns that no deployed pipeline has any more, for example after a pipeline was renamed or removed. It owns an app whose namespace starts with `org.empaia.rationai.` and whose image starts with `http::<jesTarget>/`. Apps of other deployments and container apps under the same namespace prefix are left alone.

A pass runs at control-plane start and again whenever the set of apps changes. The control plane reloads a changed catalog without a restart, and registration looks at the apps of the catalog in use every `CATALOG_RELOAD_SECONDS`. So adding `providers.empaia` to a pipeline, or changing it, takes effect with a `helm upgrade` alone.

A failed pass is retried every 60 seconds until it succeeds. The first two failures are logged as warnings and later ones as errors: `EMPAIA app registration failed N time(s), retrying in 60 s: HTTP <status> from <url>`. A reloaded catalog whose apps fail validation keeps the previous apps registered and logs why.

Every control-plane replica registers on its own. The requests are idempotent, so that is safe. Between two replicas' reloads of a new catalog, the one still on the old catalog may retire a new app or its triggers; the replica that reloads last restores them.

`jesTarget` identifies the deployment. Two deployments that share one EMPAIA installation need different targets, or each retires the other's apps.

!!! note
    Registration posts to the routes of the marketplace mock that EMPAIA test installations run (`/v1/custom-mock/portal-apps`). A production marketplace lists apps through its portal's review instead, so self-registration is for installations with the mock.

## One Job

```mermaid
sequenceDiagram
    participant U as User or Workbench Daemon
    participant J as Job Execution Service
    participant C as Control plane (/v1/empaia)
    participant S as Scheduler
    participant R as Pipeline runner
    participant A as App Service

    U->>J: start a job of the app
    J->>C: POST /v1/empaia/pipelines/{id} (app_api, job_id, access_token)
    C->>A: read configuration, mode, standalone parameters, which inputs exist
    C->>S: admit the execution (pipeline resolved with the job's parameters)
    C-->>J: 202, Location /v1/empaia/executions/{execution}
    S->>R: run the resolved pipeline
    R->>A: locate the slide, read drawn shapes, report progress
    R-->>S: output file in the job's workspace
    S->>A: publish the output, then finalize the job
    loop until a final status
        J->>C: GET /v1/empaia/executions/{execution}
        C-->>J: status
    end
```

### Submission

JES posts three fields:

```json
{"app_api": "<App Service URL>", "job_id": "<job>", "access_token": "<job token>"}
```

Before anything is stored, the adapter (`src/model_service/providers/empaia/jobs/adapter.py`):

1. refuses an `app_api` that is not equal to, or below, a URL listed in `empaia.apiUrls`, so a job token is only ever sent to a known App Service;
2. reads the token's expiry (`exp`) and caps the execution's deadline at it;
3. refuses a pipeline that is not deployed or has no `providers.empaia`;
4. asks the App Service for the job's configuration and mode, the values of its standalone parameters, and which optional inputs the job has;
5. records each input's EAD type and the output's publisher, so the job finishes the way it was admitted even if the catalog changes meanwhile.

The scheduler then resolves the pipeline with the job's parameters. A value the pipeline does not accept refuses the job with 422.

Submission is idempotent per App Service URL and job ID. Posting the same job again returns the existing execution with 200 instead of 202.

The job token is stored encrypted with the execution (`PROVIDER_CONTEXT_KEY`) and dropped when the execution's work has ended.

### Routes

| Route | For | Answers |
| --- | --- | --- |
| `POST /v1/empaia/pipelines/{pipeline_id}` | start a job | 202 new, 200 repeat, with `Location`; 404 `unknown_pipeline`, 409 `schedule_conflict`, 422 `invalid_request`, 503 `scheduling_unavailable` |
| `GET /v1/empaia/executions/{execution_id}` | poll | `{"status": …, "message": …}` |
| `DELETE /v1/empaia/executions/{execution_id}` | cancel | the status after cancelling |

`status` is an execution status: `queued`, `running`, `succeeded`, `failed` or `cancelled`. A failed or cancelled execution is reported as `running` until the App Service has been told, because JES ends the job as soon as it sees a final status and the job would otherwise end without its reason.

The routes pass through the same authentication hooks as the rest of the API, which let every caller in by default.

### Modes and Priority

| Mode | Started by | Inputs the job has | Priority |
| --- | --- | --- | --- |
| `standalone` | a user in the viewer, who draws the region and fills in the listed parameters | every input | high |
| `preprocessing` | EMPAIA, for a new slide that matches a trigger | the required inputs only: the slide | normal |

The scheduler claims high-priority executions first. Someone waits for a standalone job; preprocessing runs unattended. Only providers set a priority. Callers of the HTTP API cannot.

An optional input is taken when the job has it. That is how one pipeline with an optional `region_of_interest` serves both modes: a standalone job scores the drawn region, a preprocessing job the whole slide.

### Parameters

A job's value of a pipeline parameter is, later entries winning:

1. the pipeline's `default`;
2. the app's configuration in the installation (global and customer sections), for keys that are parameters of the pipeline;
3. in standalone mode, the value the user entered, for the parameters listed under `modes.standalone.parameters`.

Configuration keys that are not parameters are ignored and logged, except the viewer's own key. Preprocessing jobs have no form, so they run on the default and the configuration.

### Inputs

The runner makes each input a local file through its converter, in a workspace of its own for the attempt:

```text
<EMPAIA_WORKSPACE_ROOT>/<hash of App Service URL and job ID>/<hash of the attempt>/
  inputs/<name>/…
  outputs/…
```

What each input type becomes (the slide file, or drawn shapes as a [`regions`](../reference/formats.md#regions) file) is listed per converter in the [component reference](../reference/components.md#converters). Shapes are in level-0 pixels of the slide. Inputs are deleted when the attempt ends; the output stays until it is published.

### Slides

Model Service does not download slides. The `wsi` converter asks the App Service where the slide service stores the file and links that path into the workspace. For this to work the deployment mounts the installation's slide volume read-only at the same path the slide service uses (`empaia.slideVolume`), in the control plane and in the workers. That mount path is `EMPAIA_SLIDE_ROOT`.

A job reads its own slide and no other file the App Service might name. These are refused:

- a slide for which the slide service gives no path;
- a path that, with links resolved, lies outside `EMPAIA_SLIDE_ROOT`;
- a MIRAX slide whose data directory is a symbolic link.

A MIRAX `.mrxs` file is linked together with its data directory. A path that does not exist in the runner's pod is a retryable failure, since the volume may not be mounted yet.

### Outputs

When the run has succeeded, the control plane publishes its output file through the publisher recorded at admission:

- `continuous_pixelmap` publishes a one-channel score grid as a pixelmap on the slide. Scores must be probabilities.
- `primitive` publishes a `value` file as one `bool`, `integer`, `float` or `string`.

The [component reference](../reference/components.md#publishers) has the details of both. Other value types have no publisher. A pipeline whose output is an embedding table, regions or a multi-channel score grid cannot be offered in EMPAIA, and the catalog load says so. A pipeline has one output, so an app publishes one. Publishing a new EAD type means writing a publisher ([Writing a Component](../guides/writing-components.md#empaia-converters-and-publishers)).

Publication prepares the output first, which reads and checks the file and writes nothing. Only then does it write, and last it finalizes the job. After a successful publication the job's workspace is removed.

With `empaia.pixelmapDirectWrite` the control plane writes pixelmap tiles straight into the installation's pixelmap store on the slide volume instead of uploading them over HTTP.

While a run is in progress, the runner reports its progress to the App Service, and the viewer shows it.

## Failure Behaviour

**A job that cannot be admitted** is refused at submission: 422 for a request that will never work (an App Service URL that is not allowed, a token without an expiry, a pipeline not offered, a rejected credential) and 503 `scheduling_unavailable` when the App Service does not answer, so JES can try again.

**A run that fails** is retried like any execution. When it fails for good or is cancelled, the control plane removes the job's workspace and reports the failure to the App Service, with a message that is safe to show. EMPAIA shows at most 255 characters; a longer message is cut on whole entries and ends with how many were left out. A cancelled job is reported as `execution was cancelled`.

**A publication that fails** is handled by what the App Service answered (`src/model_service/providers/empaia/app_service/http.py`):

| Answer to a write | Retried | Why |
| --- | --- | --- |
| 429 | yes, up to `PROVIDER_FINISH_ATTEMPTS` | The request was refused, so nothing was written. |
| 5xx, a connection error or a timeout | no | The write may have been applied. Repeating it could publish the output twice. |
| 401 or 403 | no | The job credential was rejected. |
| another 4xx, or an answer that is not the expected JSON | no | The request itself is wrong. |

A failed read during publication (for example the slide's levels) is retried when the App Service was unavailable. Once one output has been written, any later failure counts as an unknown outcome and is not retried.

A publication that is not retried fails the execution with the code `empaia_finish_failed`, and the failure is reported to the App Service. A partly written pixelmap can remain in EMPAIA in that case.

Before the first write the control plane records, under its lease on the execution, that a write is starting. A replica that lost its claim is stopped there. A publication interrupted after that point, for example by a pod restart, is not repeated either: the execution fails with `provider_finish_outcome_unknown`.

**Deadlines.** The job token expires. The execution's deadline never lies beyond the token's expiry, and neither does the last moment for reporting a failure, since the report needs the token.

One accepted limit: the SDK's HTTP client (aiohttp) may resend a `PUT` when a reused connection drops before any answer arrives. A finalize or failure report that did land can then come back as rejected and be recorded as a rejection with a known outcome.

## Enabling EMPAIA

EMPAIA is off by default. Turning it on is a step of the [Deployment Guide](../guides/deployment-guide.md#step-4-enable-empaia-optional), every key is in the [Configuration Reference](../guides/configuration-reference.md#empaia-settings), and symptoms and fixes are in [Troubleshooting](../guides/troubleshooting.md#empaia-jobs).

## Related Guides

- [Adding a Pipeline](../guides/adding-pipelines.md#offer-it-in-empaia)
- [Writing a Component](../guides/writing-components.md#empaia-converters-and-publishers)
- [Request Lifecycle](request-lifecycle.md)
- [Deployment Guide](../guides/deployment-guide.md)
