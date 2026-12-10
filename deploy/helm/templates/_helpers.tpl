{{/*
Proxy environment variables from a map of name to value (proxy.head or
proxy.workers), sorted by name; nothing for an empty map.
*/}}
{{- define "model-service.proxyEnv" -}}
{{- range $name, $value := . }}
- name: {{ $name }}
  value: {{ $value | quote }}
{{- end }}
{{- end }}


{{/*
EMPAIA settings (EmpaiaSettings) for every process that talks to App Service.
The EMPAIA helpers render nothing while empaia.apiUrls is empty.
*/}}
{{- define "model-service.empaiaEnv" -}}
{{- if .Values.empaia.apiUrls -}}
- name: EMPAIA_API_URLS
  value: {{ .Values.empaia.apiUrls | toJson | quote }}
- name: EMPAIA_WORKSPACE_ROOT
  value: {{ .Values.empaia.workspaceRoot | quote }}
{{- with .Values.empaia.slideVolume }}
{{- if .existingClaim }}
- name: EMPAIA_SLIDE_ROOT
  value: {{ .mountPath | quote }}
{{- end }}
{{- end }}
{{- end }}
{{- end }}

{{/*
The installation's slide volume, where direct access links slides from. It is
read-only at the volume, not only the mount, so kubelet never re-owns the
EMPAIA files to this pod's fsGroup. With empaia.pixelmapDirectWrite the control
plane mounts the claim read-write instead and has no fsGroup.
*/}}
{{- define "model-service.slideVolumeMount" -}}
{{- with .Values.empaia.slideVolume }}
{{- if and $.Values.empaia.apiUrls .existingClaim }}
- name: empaia-slides
  mountPath: {{ required "empaia.slideVolume.mountPath is required with a claim" .mountPath | quote }}
  readOnly: true
{{- end }}
{{- end }}
{{- end }}

{{- define "model-service.slideVolume" -}}
{{- with .Values.empaia.slideVolume }}
{{- if and $.Values.empaia.apiUrls .existingClaim }}
- name: empaia-slides
  persistentVolumeClaim:
    claimName: {{ .existingClaim | quote }}
    readOnly: true
{{- end }}
{{- end }}
{{- end }}

{{/* Extra DNS search domains, for installations that hand out short App Service names. */}}
{{- define "model-service.empaiaDns" -}}
{{- if .Values.empaia.apiUrls }}
{{- with .Values.empaia.dnsSearches }}
dnsConfig:
  searches: {{ toJson . }}
{{- end }}
{{- end }}
{{- end }}

{{/*
Every CPU worker group's temp folder: TMPDIR on an emptyDir of tmpDir.size, on
the node's disk. A stitch gather keeps its map there; libvips spills there.
Each CPU worker file includes all three.
*/}}
{{- define "model-service.tmpDirEnv" -}}
- name: TMPDIR
  value: /mnt/tmp
{{- end }}

{{- define "model-service.tmpDirVolumeMount" -}}
- name: tmp
  mountPath: /mnt/tmp
{{- end }}

{{- define "model-service.tmpDirVolume" -}}
- name: tmp
  emptyDir:
    sizeLimit: {{ required "tmpDir.size is required" .Values.tmpDir.size }}
{{- end }}

{{/*
The environment of every Ray container: thread limits and log settings.
*/}}
{{- define "model-service.rayEnv" -}}
{{ include "model-service.rayThreadEnv" . }}
{{ include "model-service.rayLogEnv" . }}
{{- end -}}

{{/*
Ray's gRPC pools otherwise size themselves to the node's CPUs, not the pod's:
on 192-CPU nodes a Ray head then needs about 1,500 threads, over the cluster's
1024 PIDs per pod.
*/}}
{{- define "model-service.rayThreadEnv" -}}
- name: RAY_worker_num_grpc_internal_threads
  value: "1"
- name: RAY_num_server_call_thread
  value: "1"
- name: RAY_core_worker_num_server_call_thread
  value: "1"
{{- end -}}

{{/*
Ray logs go to the container's stdout/stderr, where the cluster's log collector
picks them up, instead of files under /tmp/ray. Serve still writes its own
rotating JSON files; the rotation settings bound those. The event-stats and
GCS debug-state dumps would otherwise fill stdout every minute; they are put
off to once a day. Not -1: Ray 2.58's GCS then dumps in a tight loop
(gcs_server.cc schedules it without the -1 check the raylet has).
*/}}
{{- define "model-service.rayLogEnv" -}}
- name: RAY_LOG_TO_STDERR
  value: "1"
- name: RAY_SERVE_LOG_TO_STDERR
  value: "1"
- name: RAY_event_stats_print_interval_ms
  value: "86400000"
{{ include "model-service.rayLogRotationEnv" . }}
{{- end -}}

{{- define "model-service.rayLogRotationEnv" -}}
- name: RAY_ROTATION_MAX_BYTES
  value: "10485760"
- name: RAY_ROTATION_BACKUP_COUNT
  value: "1"
{{- end -}}

{{/*
A CPU-only Serve deployment (the pipeline runner): `deployment`
with cpuWorkerResource.perReplica of the cpuWorkerResource.name Ray resource
added to its ray_actor_options.resources, so Ray places its replicas only on
CPU worker groups. Takes dict "root" ($) and "deployment". Renders YAML.
*/}}
{{- define "model-service.cpuOnlyDeployment" -}}
{{- $marker := required "cpuWorkerResource is required" .root.Values.cpuWorkerResource }}
{{- $deployment := deepCopy (.deployment | default dict) }}
{{- $actor := get $deployment "ray_actor_options" | default dict }}
{{- $resources := get $actor "resources" | default dict }}
{{- $_ := set $resources $marker.name $marker.perReplica }}
{{- $_ := set $actor "resources" $resources }}
{{- $_ := set $deployment "ray_actor_options" $actor }}
{{- toYaml $deployment }}
{{- end }}

{{/*
The rayStartParams `resources` value of a CPU worker group: perWorker of the
cpuWorkerResource.name Ray resource, quoted the way KubeRay and Ray's
autoscaler expect ('"{\"cpu_worker\":100}"').
*/}}
{{- define "model-service.cpuWorkerRayResources" -}}
{{- $marker := required "cpuWorkerResource is required" .Values.cpuWorkerResource }}
{{- dict $marker.name $marker.perWorker | toJson | replace "\"" "\\\"" | printf "\"%s\"" | squote }}
{{- end }}

{{/*
Deep-merge `patch` over `base` the way the catalog loader does
(model_service.catalog.merge): mappings merge key by key, any other value
replaces, null removes the key. Not sprig's mergeOverwrite, which keeps the
base value when the patch says false, 0 or "". Renders JSON.
*/}}
{{- define "model-service.deepMerge" -}}
{{- $merged := deepCopy .base }}
{{- range $key, $value := .patch }}
{{- if kindIs "invalid" $value }}
{{- $_ := unset $merged $key }}
{{- else if and (kindIs "map" $value) (kindIs "map" (get $merged $key)) }}
{{- $_ := set $merged $key (include "model-service.deepMerge" (dict "base" (get $merged $key) "patch" $value) | fromJson) }}
{{- else }}
{{- $_ := set $merged $key $value }}
{{- end }}
{{- end }}
{{- toJson $merged }}
{{- end }}

{{/*
The documents of one catalog folder this release deploys, as JSON
{id: document}: each catalog/<folder>/<id>.yaml (through the chart's `catalog`
symlink to the repo's catalog/) that the values key `key` selects (["*"] or
named IDs), with its environments/<environment>/<folder>/<id>.yaml
patch merged in. Takes dict "root" ($), "folder" and "key".
*/}}
{{- define "model-service.catalogDocuments" -}}
{{- $root := .root }}
{{- $folder := .folder }}
{{- $selected := index $root.Values .key | default list }}
{{- $env := $root.Values.environment | default "" }}
{{- $documents := dict }}
{{- range $path, $_ := $root.Files.Glob (printf "catalog/%s/*.yaml" $folder) }}
{{- $id := base $path | trimSuffix ".yaml" }}
{{- if or (has "*" $selected) (has $id $selected) }}
{{- $document := $root.Files.Get $path | fromYaml | default dict }}
{{- if hasKey $document "Error" }}{{ fail (printf "%s is not valid YAML: %s" $path $document.Error) }}{{ end }}
{{- $patch := $root.Files.Get (printf "environments/%s/%s/%s" $env $folder (base $path)) }}
{{- if and $env $patch }}
{{- $document = include "model-service.deepMerge" (dict "base" $document "patch" (fromYaml $patch | default dict)) | fromJson }}
{{- end }}
{{- $_ := set $documents $id $document }}
{{- end }}
{{- end }}
{{- range $path, $_ := $root.Files.Glob (printf "environments/%s/%s/*.yaml" $env $folder) }}
{{- if not ($root.Files.Get (printf "catalog/%s/%s" $folder (base $path))) }}{{ fail (printf "%s patches a file catalog/%s/ does not have" $path $folder) }}{{ end }}
{{- end }}
{{- range $selected }}
{{- if and (ne . "*") (not (hasKey $documents .)) }}{{ fail (printf "%s names %s, but catalog/%s/%s.yaml does not exist" $.key . $folder .) }}{{ end }}
{{- end }}
{{- toJson $documents }}
{{- end }}

{{/*
The models this release deploys, as JSON {id: document}: the
catalog/models/ files `models` selects, patched for `environment`.
*/}}
{{- define "model-service.models" -}}
{{- include "model-service.catalogDocuments" (dict "root" . "folder" "models" "key" "models") }}
{{- end }}

{{/*
The pipelines this release deploys, as JSON {id: document}: the
catalog/pipelines/ files `pipelines` selects, patched for `environment`. An
pipeline whose `{model: <id>}` step names a model this release does not
deploy fails the render, naming both.
*/}}
{{- define "model-service.pipelines" -}}
{{- $pipelines := include "model-service.catalogDocuments" (dict "root" . "folder" "pipelines" "key" "pipelines") | fromJson }}
{{- $models := include "model-service.models" . | fromJson }}
{{- range $id, $pipeline := $pipelines }}
{{- range $pipeline.steps | default list }}
{{- if and (kindIs "map" .) (hasKey . "model") (not (hasKey $models (toString .model))) }}
{{- fail (printf "pipeline %s calls model %s, which this release does not deploy: add it to models or leave %s out of pipelines" $id .model $id) }}
{{- end }}
{{- end }}
{{- end }}
{{- toJson $pipelines }}
{{- end }}

{{/*
One model's Serve application (the contract in
model_service/model_host/__init__.py), plus the environment's env vars (modelSettings.env) as the replica's runtime_env.
modelSettings.setupTimeoutSeconds, when set, goes to the application's
runtime_env.config. A model without a GPU requests cpuWorkerResource.
Takes dict "id", "document", "settings" and "cpuWorkerResource".
*/}}
{{- define "model-service.modelApplication" -}}
{{- $id := .id }}
{{- $model := .document }}
{{- $batch := int64 (required (printf "model %s needs batching.max_size" $id) (dig "batching" "max_size" nil $model)) }}
{{- $serving := $model.serving | default dict }}
{{- $resources := $model.resources | default dict }}
{{- $memory := required (printf "model %s needs resources.memory_gib" $id) $resources.memory_gib }}
{{- $actor := dict "num_cpus" ($resources.cpus | default 1) "num_gpus" ($resources.gpus | default 0) "memory" (mulf $memory 1073741824 | int64) }}
{{- /* Without a GPU, the replica stays off GPU workers, like the pipeline runner. */}}
{{- if not ($resources.gpus | default 0) }}
{{- $marker := required "cpuWorkerResource is required" .cpuWorkerResource }}
{{- $_ := set $actor "resources" (dict $marker.name $marker.perReplica) }}
{{- end }}
{{- with .settings.env }}
{{- $_ := set $actor "runtime_env" (dict "env_vars" .) }}
{{- end }}
{{- $autoscaling := dict "min_replicas" ($serving.min_replicas | default 0) "max_replicas" ($serving.max_replicas | default 4) "target_ongoing_requests" ($serving.target_ongoing_requests | default (max (div $batch 2) 1)) }}
{{- if not (kindIs "invalid" $serving.downscale_delay_s) }}
{{- $_ := set $autoscaling "downscale_delay_s" $serving.downscale_delay_s }}
{{- end }}
{{- $userConfig := dict "id" $id "declaration" $model "cache_root" (required "modelSettings.cacheRoot is required" .settings.cacheRoot) }}
{{- $deployment := dict "name" "Model" "max_ongoing_requests" ($serving.max_ongoing_requests | default (mul 2 $batch)) "max_queued_requests" ($serving.max_queued_requests | default (mul 16 $batch)) "autoscaling_config" $autoscaling "ray_actor_options" $actor "user_config" $userConfig }}
{{- $application := dict "name" $id "route_prefix" (printf "/%s" $id) "import_path" "model_service.model_host.serve:app" "deployments" (list $deployment) }}
{{- with .settings.setupTimeoutSeconds }}
{{- $_ := set $application "runtime_env" (dict "config" (dict "setup_timeout_seconds" (int64 .))) }}
{{- end }}
{{- toYaml $application }}
{{- end }}


{{/*
The environment a release deploys; every template that needs one calls this
first, so a missing environment is the error a render reports.
*/}}
{{- define "model-service.environment" -}}
{{- required "environment is required: the folder in environments/ this release deploys" .Values.environment -}}
{{- end }}
