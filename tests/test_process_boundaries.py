"""Each process imports only its own packages: the control plane never loads Ray, replicas never load it.

The processes: the control plane (`control_plane/`), the generic model host
(`model_host/`) and the pipeline runner (`pipeline_runner/`); `catalog/`,
`registry/` and `contracts/` are shared and stay light, and so does the
top-level `components` package every process scans, with its value types.
`components` imports nothing from `model_service` at run time, inside functions
included; the EMPAIA converters and publishers reach the provider through
`components.EmpaiaJobGateway`.

The packages of `model_service` form one graph (arrows mean "imports"):
components <- registry <- catalog <- contracts <- http <- control_plane |
pipeline_runner | providers/* <- composition (+ reference). `LAYERS` lists
what each package may not import, type-only imports included; only the
composition roots name the providers.
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path


SRC = Path(__file__).resolve().parents[1] / "src"
CATALOG = SRC.parent / "catalog"


def loaded_modules(module: str, then: str = "") -> set[str]:
    """Import `module` in a fresh interpreter, run `then`, and list every module loaded."""
    script = "; ".join(
        filter(
            None,
            [
                f"import json, sys, {module}",
                then,
                "print(json.dumps(sorted(sys.modules)))",
            ],
        )
    )
    env = {**os.environ, "PYTHONPATH": str(SRC)}
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    return set(json.loads(result.stdout.splitlines()[-1]))


def runtime_imports(path: Path) -> list[str]:
    """The modules a file imports outside `if TYPE_CHECKING:` blocks, at any depth."""
    found: list[str] = []

    def visit(node: ast.AST) -> None:
        if isinstance(node, ast.If) and ast.unparse(node.test) == "TYPE_CHECKING":
            for statement in node.orelse:
                visit(statement)
            return
        if isinstance(node, ast.Import):
            found.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.append(node.module)
        for child in ast.iter_child_nodes(node):
            visit(child)

    visit(ast.parse(path.read_text()))
    return found


def all_imports(path: Path) -> list[str]:
    """The modules a file imports anywhere, `if TYPE_CHECKING:` blocks and functions included."""
    found: list[str] = []
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.append(node.module)
    return found


def imported_names(path: Path) -> set[str]:
    """Every module or name a file imports, qualified: `from a import b` gives `a` and `a.b`."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


SERVICE = SRC / "model_service"
# Each package of `model_service`, and the packages it may not import.
LAYERS = {
    "registry": (
        "catalog",
        "contracts",
        "http",
        "control_plane",
        "pipeline_runner",
        "providers",
        "composition",
    ),
    "catalog": ("http", "control_plane", "pipeline_runner", "providers", "composition"),
    "contracts": (
        "catalog",
        "http",
        "control_plane",
        "pipeline_runner",
        "providers",
        "composition",
    ),
    "http": ("control_plane", "pipeline_runner", "providers", "composition"),
    "control_plane": ("pipeline_runner", "providers", "composition"),
    "pipeline_runner": ("control_plane", "providers", "composition"),
    "providers": ("control_plane", "pipeline_runner", "composition"),
}


def under(modules: set[str], *packages: str) -> list[str]:
    """The modules that are one of `packages` or inside them."""
    return sorted(
        m for m in modules for p in packages if m == p or m.startswith(p + ".")
    )


class ProcessBoundaryTests(unittest.TestCase):
    def test_each_package_imports_only_the_layers_below_it(self) -> None:
        offenders = [
            f"{path.relative_to(SRC)}: {module}"
            for package, forbidden in LAYERS.items()
            for path in sorted((SERVICE / package).rglob("*.py"))
            for module in all_imports(path)
            if under({module}, *(f"model_service.{name}" for name in forbidden))
        ]

        self.assertEqual(offenders, [])

    def test_every_provider_is_wired_into_both_composition_roots(self) -> None:
        """A provider missing from one root would serve jobs the other process can't run."""
        providers = sorted(
            path.name
            for path in (SERVICE / "providers").iterdir()
            if (path / "__init__.py").exists()
        )
        for root, module in (
            ("control_plane", "control_plane"),
            ("pipeline_runner", "runner"),
        ):
            with self.subTest(root):
                named = imported_names(SERVICE / "composition" / f"{root}.py")
                wired = [
                    name
                    for name in providers
                    if f"model_service.providers.{name}.{module}" in named
                ]
                self.assertEqual(wired, providers)

    def test_the_control_plane_loads_no_ray_and_no_replica_code(self) -> None:
        modules = loaded_modules(
            "model_service.control_plane.app_factory, "
            "model_service.providers.shared_storage.control_plane, "
            "model_service.providers.empaia.control_plane"
        )

        self.assertEqual(
            under(
                modules,
                "ray",
                "onnxruntime",
                "torch",
                "timm",
                "mlflow",
                "ratiopath",
                "pyvips",
                "openslide",
                "model_service.model_host.serve",
                "model_service.pipeline_runner",
                "components.slides",
            ),
            [],
        )

    def test_every_component_and_the_catalog_load_without_libraries_the_control_plane_does_not_install(
        self,
    ) -> None:
        """The control plane validates catalogs, so loading them needs only its own libraries."""
        modules = loaded_modules(
            "model_service.composition.catalog, model_service.registry",
            then=(
                "model_service.registry.default_registry(); "
                "model_service.composition.catalog.load_catalog("
                f"__import__('pathlib').Path({str(CATALOG)!r}))"
            ),
        )

        self.assertEqual(
            under(
                modules,
                "ray",
                "onnxruntime",
                "torch",
                "timm",
                "mlflow",
                "openslide",
                "pyvips",
                "ratiopath",
            ),
            [],
        )

    def test_components_never_import_the_service(self) -> None:
        root = SRC / "components"
        offenders = [
            f"{path.relative_to(SRC)}: {module}"
            for path in sorted(root.rglob("*.py"))
            for module in runtime_imports(path)
            if module == "model_service" or module.startswith("model_service.")
        ]

        self.assertEqual(offenders, [])

    def test_the_value_types_load_without_libraries_the_control_plane_does_not_install(
        self,
    ) -> None:
        """The catalog checks values by type name, so the scan needs only the control plane's libraries."""
        modules = loaded_modules("components.value_types")

        self.assertEqual(
            under(
                modules,
                "ray",
                "onnxruntime",
                "torch",
                "timm",
                "mlflow",
                "openslide",
                "pyvips",
                "ratiopath",
                "model_service",
            ),
            [],
        )

    def test_the_replicas_load_no_control_plane_code(self) -> None:
        for serve in (
            "model_service.composition.pipeline_runner",
            "model_service.model_host.serve",
        ):
            with self.subTest(serve):
                modules = loaded_modules(serve)
                self.assertEqual(under(modules, "model_service.control_plane"), [])

    def test_the_model_replica_loads_no_runner_or_slide_code(self) -> None:
        modules = loaded_modules("model_service.model_host.serve")

        self.assertEqual(
            under(
                modules,
                "model_service.pipeline_runner",
                "components.slides",
                "openslide",
                "pyvips",
            ),
            [],
        )

    def test_the_model_host_core_loads_without_ray(self) -> None:
        """Only the Serve wrapper needs Ray; the chart's tests and tools use the rest."""
        modules = loaded_modules(
            "model_service.model_host.deployment, model_service.model_host.host"
        )

        self.assertEqual(
            under(
                modules,
                "ray",
                "onnxruntime",
                "torch",
                "mlflow",
                "model_service.control_plane",
            ),
            [],
        )

    def test_the_pipeline_runner_core_loads_without_ray(self) -> None:
        """Only its Serve wrapper may need Ray; slide libraries load per run."""
        modules = loaded_modules("model_service.pipeline_runner")

        self.assertEqual(
            under(
                modules,
                "ray",
                "onnxruntime",
                "torch",
                "openslide",
                "pyvips",
                "ratiopath",
                "model_service.control_plane",
            ),
            [],
        )
