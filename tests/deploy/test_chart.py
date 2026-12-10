"""What the Helm chart renders from `catalog/`, checked with `helm template`."""

from __future__ import annotations

import base64
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from model_service.composition.catalog import SECTIONS, load_catalog
from model_service.control_plane.catalog_mount import MountedCatalog
from model_service.providers.empaia.section import EMPAIA
from tests.support.paths import RATIONAI_TEST


REPO = Path(__file__).resolve().parents[2]
CHART = REPO / "deploy" / "helm"
CATALOG = REPO / "catalog"
TEST_VALUES = CHART / "environments" / "rationai-test" / "values.yaml"
SENSITIVE_VALUES = CHART / "environments" / "sensitive-cluster" / "values.yaml"
FAKE_SECRETS = Path(__file__).parent / "fake-secrets.yaml"
# What sensitive-cluster leaves for whoever installs it to fill in.
SENSITIVE_PLACEHOLDERS = {
    "rayImage.tag": "t",
    "rayGpuImage.tag": "t",
    "controlPlane.image.tag": "t",
    "secrets.huggingface.token": "hf",
}
TEST_MODELS = ("episeg-1", "prostate-classifier-1", "prov-gigapath", "virchow2")
TEST_PIPELINES = (
    "prostate-heatmap",
    "virchow2-embeddings",
    "prov-gigapath-embeddings",
    "episeg-heatmap",
)
BASE_VALUES = CHART / "values.yaml"

pytestmark = pytest.mark.skipif(shutil.which("helm") is None, reason="needs helm")


def render(
    *values: Path, chart: Path = CHART, **settings: object
) -> dict[tuple[str, str], Any]:
    """Render the chart and index its objects by kind and name.

    Args:
        values: Values files, in order.
        chart: The chart to render.
        settings: `--set-json` overrides by key.

    Returns:
        Every rendered object, keyed by `(kind, metadata.name)`.
    """
    command = ["helm", "template", "model-service", str(chart)]
    for path in values:
        command += ["-f", str(path)]
    if TEST_VALUES in values:
        command += ["-f", str(FAKE_SECRETS)]
    for key, value in settings.items():
        command += ["--set-json", f"{key}={json.dumps(value)}"]
    result = subprocess.run(command, capture_output=True, text=True, check=True)
    objects = [o for o in yaml.safe_load_all(result.stdout) if o]
    return {(o["kind"], o["metadata"]["name"]): o for o in objects}


def applications(objects: dict[tuple[str, str], Any]) -> dict[str, Any]:
    """The Serve applications of the rendered RayService, by name."""
    service = objects[("RayService", "model-service")]
    config = yaml.safe_load(service["spec"]["serveConfigV2"])
    return {app["name"]: app for app in config["applications"]}


def cpu_worker_resource() -> dict[str, Any]:
    """The base values' `cpuWorkerResource`: the custom resource keeping CPU-only apps off GPU workers."""
    return yaml.safe_load(BASE_VALUES.read_text(encoding="utf-8"))["cpuWorkerResource"]


def catalog_data(objects: dict[tuple[str, str], Any]) -> dict[str, Any]:
    """The control plane's catalog ConfigMap, each key decoded from JSON."""
    data = objects[("ConfigMap", "model-service-model-catalog")]["data"]
    return {key: json.loads(text) for key, text in data.items()}


def test_an_environment_deploys_its_models_and_one_runner() -> None:
    apps = applications(render(TEST_VALUES))

    assert set(apps) == {*TEST_MODELS, "pipeline-runner"}
    assert {apps[i]["import_path"] for i in TEST_MODELS} == {
        "model_service.model_host.serve:app"
    }


def sensitive(**settings: object) -> dict[tuple[str, str], Any]:
    """Render sensitive-cluster with its placeholders filled in."""
    return render(SENSITIVE_VALUES, chart=CHART, **SENSITIVE_PLACEHOLDERS, **settings)


def test_sensitive_cluster_names_each_placeholder_it_needs() -> None:
    for key in SENSITIVE_PLACEHOLDERS:
        filled = {k: v for k, v in SENSITIVE_PLACEHOLDERS.items() if k != key}
        with pytest.raises(subprocess.CalledProcessError) as failed:
            render(SENSITIVE_VALUES, chart=CHART, **filled)
        assert f"{key} is required" in failed.value.stderr


def test_a_release_needs_an_environment() -> None:
    with pytest.raises(subprocess.CalledProcessError) as failed:
        render(workers=["cpu"])

    assert "environment is required" in failed.value.stderr


def test_sensitive_cluster_serves_every_model_on_the_generic_host() -> None:
    apps = applications(sensitive())

    assert set(apps) == {
        *load_catalog(CATALOG).models,
        "pipeline-runner",
    }
    assert {
        app["import_path"] for app in apps.values() if app["name"] != "pipeline-runner"
    } == {"model_service.model_host.serve:app"}


def test_the_control_plane_catalog_carries_the_deployed_models() -> None:
    data = catalog_data(render(TEST_VALUES))
    catalog = load_catalog(CATALOG, RATIONAI_TEST)
    entries = catalog.models
    pipelines = catalog.pipelines

    assert data["catalog.json"] == {
        "models": {model_id: entries[model_id].declaration for model_id in TEST_MODELS},
        "pipelines": {
            pipeline_id: pipelines[pipeline_id].declaration
            for pipeline_id in TEST_PIPELINES
        },
    }
    # The catalog is all the control plane reads.
    assert set(data) == {"catalog.json"}
    assert (
        "empaia" in data["catalog.json"]["pipelines"]["prostate-heatmap"]["providers"]
    )


def test_the_control_plane_reads_the_rendered_catalog(tmp_path: Path) -> None:
    data = render(TEST_VALUES)[("ConfigMap", "model-service-model-catalog")]["data"]
    for name, text in data.items():
        (tmp_path / name).write_text(text, encoding="utf-8")

    catalog = MountedCatalog(tmp_path, SECTIONS)

    served = catalog.resolved.models
    assert tuple(sorted(served)) == TEST_MODELS
    assert served["prostate-classifier-1"].takes.shape == (3, 512, 512)
    prostate = catalog.resolved.pipelines["prostate-heatmap"]
    assert prostate.offer(EMPAIA) is not None
    assert sorted(catalog.resolved.pipelines) == sorted(TEST_PIPELINES)


def test_an_environment_deploys_a_named_subset_or_none() -> None:
    none = render(TEST_VALUES, models=[], pipelines=[])
    named = render(
        TEST_VALUES,
        models=["prostate-classifier-1"],
        pipelines=["prostate-heatmap"],
    )

    assert not {"prostate-classifier-1", "pipeline-runner"} & set(applications(none))
    assert catalog_data(none)["catalog.json"] == {"models": {}, "pipelines": {}}
    assert "prostate-classifier-1" in applications(named)


def test_a_named_model_without_a_file_fails_the_render() -> None:
    with pytest.raises(subprocess.CalledProcessError) as failed:
        render(TEST_VALUES, models=["no-such-model"])

    assert "no-such-model" in failed.value.stderr


def test_catalog_changes_reach_the_control_plane_without_rolling_it() -> None:
    api = render(TEST_VALUES)[("Deployment", "model-service-control-plane")]
    pod = api["spec"]["template"]
    container = pod["spec"]["containers"][0]
    (mount,) = [m for m in container["volumeMounts"] if m["name"] == "model-catalog"]
    (volume,) = [v for v in pod["spec"]["volumes"] if v["name"] == "model-catalog"]
    env = {e["name"]: e.get("value") for e in container["env"]}
    assert "annotations" not in pod["metadata"]
    # kubelet updates a ConfigMap volume in place only without subPath or items.
    assert "subPath" not in mount
    assert "items" not in volume["configMap"]
    assert env["MODEL_CATALOG_DIR"] == mount["mountPath"]


def test_one_pipeline_runner_serves_the_deployed_pipelines() -> None:
    values = yaml.safe_load(TEST_VALUES.read_text(encoding="utf-8"))
    sizing = values["pipelineRunner"]
    # The environment's userConfig merges over the chart's.
    base = yaml.safe_load(BASE_VALUES.read_text(encoding="utf-8"))
    user_config = {**base["pipelineRunner"]["userConfig"], **sizing["userConfig"]}
    marker = cpu_worker_resource()
    actor = {
        **sizing["deployment"]["ray_actor_options"],
        "resources": {marker["name"]: marker["perReplica"]},
    }

    runner = applications(render(TEST_VALUES))["pipeline-runner"]

    assert runner == {
        "name": "pipeline-runner",
        "route_prefix": "/pipelines",
        "import_path": "model_service.composition.pipeline_runner:app",
        "deployments": [
            {
                "name": "PipelineRunner",
                **sizing["deployment"],
                "ray_actor_options": actor,
                "user_config": {
                    "shared_storage_roots": ["/mnt/shared"],
                    **user_config,
                },
            }
        ],
    }


def test_the_runner_takes_the_runs_the_control_plane_sends_it() -> None:
    for objects in (render(TEST_VALUES), sensitive()):
        [runner] = applications(objects)["pipeline-runner"]["deployments"]
        autoscaling = runner["autoscaling_config"]
        api = objects[("Deployment", "model-service-control-plane")]
        (container,) = api["spec"]["template"]["spec"]["containers"]
        env = {e["name"]: e.get("value") for e in container["env"]}

        assert autoscaling["target_ongoing_requests"] <= runner["max_ongoing_requests"]
        assert int(env["PER_MODEL_LIMIT"]) <= (
            runner["max_ongoing_requests"] * autoscaling["max_replicas"]
        )


def test_sensitive_cluster_deploys_every_pipeline() -> None:
    data = catalog_data(sensitive())

    assert set(data["catalog.json"]["pipelines"]) == set(
        load_catalog(CATALOG).pipelines
    )


def test_a_named_pipeline_without_a_file_fails_the_render() -> None:
    with pytest.raises(subprocess.CalledProcessError) as failed:
        render(TEST_VALUES, pipelines=["no-such-pipeline"])

    assert "no-such-pipeline" in failed.value.stderr


@pytest.mark.parametrize("environment", ["rationai-test", "sensitive-cluster"])
def test_cpu_only_apps_can_only_be_placed_on_cpu_workers(environment: str) -> None:
    # The autoscaler's own reading of each worker group, rayStartParams quoting included.
    kuberay = pytest.importorskip("ray.autoscaler._private.kuberay.autoscaling_config")
    name = cpu_worker_resource()["name"]
    objects = render(TEST_VALUES) if environment == "rationai-test" else sensitive()
    service = objects[("RayService", "model-service")]
    groups = {
        group["groupName"]: kuberay._get_ray_resources_from_group_spec(group, False)
        for group in service["spec"]["rayClusterConfig"]["workerGroupSpecs"]
    }
    apps = applications(objects)
    deployments = [d for app in apps.values() for d in app["deployments"]]
    cpu_only = [d for d in deployments if not d["ray_actor_options"].get("num_gpus")]
    on_gpus = [d for d in deployments if d["ray_actor_options"].get("num_gpus")]
    requested = [
        d["ray_actor_options"].get("resources", {}).get(name, 0) for d in cpu_only
    ]
    co_located = sum(
        amount * d["autoscaling_config"]["max_replicas"]
        for amount, d in zip(requested, cpu_only, strict=True)
    )
    cpu_groups = {g: r for g, r in groups.items() if not r.get("GPU")}
    gpu_groups = {g: r for g, r in groups.items() if r.get("GPU")}

    assert "pipeline-runner" in apps
    assert cpu_groups and gpu_groups
    assert all(amount > 0 for amount in requested)
    assert all(
        resources.get(name, 0) >= co_located for resources in cpu_groups.values()
    )
    assert not any(name in resources for resources in gpu_groups.values())
    assert not any(name in d["ray_actor_options"].get("resources", {}) for d in on_gpus)


@pytest.mark.parametrize("environment", ["rationai-test", "sensitive-cluster"])
def test_every_cpu_worker_group_keeps_tmpdir_on_an_empty_dir(environment: str) -> None:
    # Stitched maps live in TMPDIR; on the container's own layer they'd fill the node.
    name = cpu_worker_resource()["name"]
    objects = render(TEST_VALUES) if environment == "rationai-test" else sensitive()
    groups = objects[("RayService", "model-service")]["spec"]["rayClusterConfig"][
        "workerGroupSpecs"
    ]
    cpu_groups = [g for g in groups if name in g["rayStartParams"].get("resources", "")]

    assert cpu_groups
    for group in cpu_groups:
        spec = group["template"]["spec"]
        [container] = spec["containers"]
        [tmpdir] = [e["value"] for e in container["env"] if e["name"] == "TMPDIR"]
        [mount] = [m for m in container["volumeMounts"] if m["mountPath"] == tmpdir]
        [volume] = [v for v in spec["volumes"] if v["name"] == mount["name"]]
        assert "emptyDir" in volume, group["groupName"]


def test_a_model_without_a_gpu_is_placed_on_cpu_workers(tmp_path: Path) -> None:
    chart = tmp_path / "helm"
    shutil.copytree(CHART, chart)
    (chart / "catalog" / "models" / "cpu-head.yaml").write_text(
        "loader: {use: local, path: /w/classifier.onnx}\n"
        "runtime: {use: onnx, tensorrt: false}\n"
        "input: {type: image, shape: [3, 224, 224], mpp: 0.5}\n"
        "output: {type: scores, shape: [1, 1, 1]}\n"
        "batching: {max_size: 64, wait_s: 0.01}\n"
        "resources: {cpus: 1, memory_gib: 1}\n",
        encoding="utf-8",
    )
    marker = cpu_worker_resource()

    apps = applications(
        render(
            SENSITIVE_VALUES,
            chart=chart,
            **SENSITIVE_PLACEHOLDERS,
            models=["cpu-head", "virchow2"],
            pipelines=[],
        )
    )

    def resources(model_id: str) -> dict[str, Any]:
        options = apps[model_id]["deployments"][0]["ray_actor_options"]
        return dict(options.get("resources", {}))

    assert resources("cpu-head") == {marker["name"]: marker["perReplica"]}
    assert resources("virchow2") == {}


def test_the_release_owns_its_database_caches_and_secrets() -> None:
    objects = render(TEST_VALUES)

    assert {
        ("PersistentVolumeClaim", "model-service-postgres-data"),
        ("Deployment", "model-service-postgres"),
        ("Service", "model-service-postgres"),
        ("PersistentVolumeClaim", "model-service-trt-cache"),
        ("PersistentVolumeClaim", "model-service-hf-cache"),
        ("Secret", "model-service-db"),
        ("Secret", "model-service-huggingface"),
        ("Secret", "model-service-mlflow"),
    } <= set(objects)
    # Uninstalling or renaming never deletes data or the generated credentials.
    for key in [k for k in objects if k[0] == "PersistentVolumeClaim"] + [
        ("Secret", "model-service-db")
    ]:
        annotations = objects[key]["metadata"].get("annotations", {})
        assert annotations.get("helm.sh/resource-policy") == "keep", key


def test_generated_database_values_fit_what_the_control_plane_reads() -> None:
    data = render(TEST_VALUES)[("Secret", "model-service-db")]["stringData"]

    key = base64.b64decode(data["provider-context-key"], altchars=b"-_", validate=True)
    assert len(key) == 32
    assert data["database-url"] == (
        f"postgresql://model_service:{data['postgres-password']}"
        "@model-service-postgres:5432/model_service"
    )


def test_a_model_on_embeddings_deploys_without_the_model_it_reads(
    tmp_path: Path,
) -> None:
    chart = tmp_path / "helm"
    shutil.copytree(CHART, chart)
    (chart / "catalog" / "models" / "tissue-classifier.yaml").write_text(
        "loader: {use: local, path: /w/classifier.onnx}\n"
        "runtime: {use: onnx, tensorrt: false}\n"
        "input: {type: embedding, shape: [2, 1280]}\n"
        "output: {type: scores, shape: [7, 1, 1]}\n"
        "batching: {max_size: 64, wait_s: 0.01}\n"
        "resources: {cpus: 1, memory_gib: 1}\n",
        encoding="utf-8",
    )

    apps = applications(
        render(
            SENSITIVE_VALUES,
            chart=chart,
            **SENSITIVE_PLACEHOLDERS,
            models=["tissue-classifier"],
            pipelines=[],
        )
    )

    user_config = apps["tissue-classifier"]["deployments"][0]["user_config"]
    assert set(user_config) == {"id", "declaration", "cache_root"}


def test_a_pipeline_naming_an_undeployed_model_fails_the_render() -> None:
    with pytest.raises(subprocess.CalledProcessError) as failed:
        render(
            TEST_VALUES,
            models=["virchow2"],
            pipelines=["prostate-heatmap"],
        )

    assert (
        "pipeline prostate-heatmap calls model prostate-classifier-1, which this"
        in (failed.value.stderr)
    )


def test_the_control_plane_writes_pixelmaps_without_re_owning_the_claim() -> None:
    objects = render(TEST_VALUES)
    pod = objects[("Deployment", "model-service-control-plane")]["spec"]["template"][
        "spec"
    ]
    container = pod["containers"][0]
    env = {e["name"]: e.get("value") for e in container["env"]}
    slides = [m for m in container["volumeMounts"] if m["name"] == "empaia-slides"]

    assert "fsGroup" not in pod["securityContext"]
    # Still group 1000, so the shared outputs stay writable.
    assert pod["securityContext"]["supplementalGroups"] == [1000]
    assert container["securityContext"]["runAsUser"] == 1000
    assert {
        "name": "empaia-slides",
        "persistentVolumeClaim": {"claimName": "test-data-storage-pvc"},
    } in pod["volumes"]
    assert {
        "name": "empaia-slides",
        "mountPath": "/data/Projects",
        "readOnly": True,
    } in slides
    assert {
        "name": "empaia-slides",
        "mountPath": "/mnt/empaia-pixelmaps",
        "subPath": "empaia/pixelmaps",
    } in slides
    assert env["PIXELMAP_DIRECT_WRITE_ENABLED"] == "true"
    assert env["PIXELMAP_DIRECT_WRITE_DATA_PATH"] == "/mnt/empaia-pixelmaps"


def test_the_proxy_comes_from_values() -> None:
    def proxy_env(objects: dict[tuple[str, str], Any]) -> list[dict[str, str]]:
        spec = objects[("RayService", "model-service")]["spec"]["rayClusterConfig"]
        pods = [spec["headGroupSpec"], *spec["workerGroupSpecs"]]
        return [
            e
            for pod in pods
            for container in pod["template"]["spec"]["containers"]
            for e in container.get("env", [])
            if e["name"].endswith("_PROXY")
        ]

    assert proxy_env(render(TEST_VALUES, proxy={"head": {}, "workers": {}})) == []
    assert {"name": "HTTPS_PROXY", "value": "http://p:1"} in proxy_env(
        render(TEST_VALUES, proxy={"head": {"HTTPS_PROXY": "http://p:1"}})
    )


def test_postgres_may_take_its_own_storage_class() -> None:
    def data_class(objects: dict[tuple[str, str], Any]) -> str:
        claim = objects[("PersistentVolumeClaim", "model-service-postgres-data")]
        return claim["spec"]["storageClassName"]

    assert data_class(render(TEST_VALUES)) == "nfs-csi"
    assert data_class(render(TEST_VALUES, postgres={"storageClassName": "rbd"})) == (
        "rbd"
    )
