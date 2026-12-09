"""Golden references: what a deployment answered, and how a later one is compared.

A reference set is a directory:

- `raw/<model>/tiles.npy`: the uint8 RGB tiles sent, shaped (n, size, size, 3);
- `raw/<model>/replies.npz`: each reply decoded to float32 in the shape
  `x-output-shape` gives, keyed `tile_<i>`;
- `raw/<model>/case.json`: the slides, levels and positions the tiles came from;
- `runs/<pipeline>/<slide>.<ext>`: the output of one synchronous run per slide.

The repo keeps only `manifest.json` (file hashes and provenance) next to this
module; the files live on the deployment's shared storage and in a local copy.
"""

from __future__ import annotations

import hashlib
import json
import math
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import numpy as np


if TYPE_CHECKING:
    from collections.abc import Iterator

    from numpy.typing import NDArray

MANIFEST = Path(__file__).with_name("manifest.json")

ReplyKind = Literal["score", "score_map", "embedding"]


@dataclass(frozen=True, slots=True)
class RawCase:
    """A model's raw route, as the references exercise it.

    Attributes:
        model: The model's ID, also its route prefix.
        kind: How its reply is compared: scores by absolute difference, an
            embedding by cosine similarity.
        tile_size: Edge of the square RGB tile it takes.
        mpp: Microns per pixel the tiles are read at.
    """

    model: str
    kind: ReplyKind
    tile_size: int
    mpp: float


@dataclass(frozen=True, slots=True)
class RunCase:
    """A pipeline with recorded references; the manifest says what recorded them.

    Attributes:
        pipeline: The pipeline ID.
        extension: The output file's extension.
    """

    pipeline: str
    extension: str


RAW_CASES = {
    case.model: case
    for case in (
        RawCase("prostate-classifier-1", "score", 512, 0.468),
        RawCase("episeg-1", "score_map", 1024, 0.468),
        RawCase("virchow2", "embedding", 224, 0.5),
        RawCase("prov-gigapath", "embedding", 256, 0.5),
    )
}

RUN_CASES = {
    case.pipeline: case
    for case in (
        RunCase("prostate-heatmap", "npz"),
        RunCase("episeg-heatmap", "npz"),
        RunCase("virchow2-embeddings", "h5"),
        RunCase("prov-gigapath-embeddings", "h5"),
    )
}

# Scores within this of the reference count as unchanged on a GPU.
SCORE_ATOL = 1e-3
# Per-tile cosine similarity an embedding must reach.
MIN_COSINE = 0.9999
# Near-blank tiles amplify GPU noise in a ViT's forward pass: a run's table may
# have up to this share of rows below MIN_COSINE, but none below the floor.
# Seen live: Prov-GigaPath, one glass tile (mean 252/255) at 0.99982 of 1687
# rows, with bit-identical preprocessing (golden-references ops note).
MAX_NOISY_ROW_SHARE = 0.001
COSINE_FLOOR = 0.9995

STALE = (
    "the reference set predates the current contract; re-record it with "
    "tests/live/generate_references.py and update tests/live/manifest.json"
)


def sha256(path: Path) -> str:
    """Hash a file.

    Args:
        path: The file.

    Returns:
        Its SHA-256 as hex.
    """
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def load_manifest() -> dict[str, object]:
    """Read the committed manifest.

    Returns:
        The manifest, or an empty one when none is committed yet.
    """
    if not MANIFEST.exists():
        return {}
    return json.loads(MANIFEST.read_text())


def check_hashes(root: Path, manifest: dict[str, object]) -> list[str]:
    """Compare a local reference set with the manifest's hashes.

    Args:
        root: The local reference directory.
        manifest: The committed manifest.

    Returns:
        One line per missing or changed file; empty when the set is intact.
    """
    problems = []
    files = manifest.get("files", {})
    assert isinstance(files, dict)
    for name, expected in files.items():
        path = root / name
        if not path.exists():
            problems.append(f"{name}: missing")
        elif sha256(path) != expected:
            problems.append(f"{name}: hash differs from the manifest")
    return problems


def cosine_rows(
    actual: NDArray[np.generic], expected: NDArray[np.generic]
) -> NDArray[np.float64]:
    """Cosine similarity of matching rows.

    Args:
        actual: Rows to check, shaped (n, d) or flattened per row.
        expected: Reference rows of the same shape.

    Returns:
        One similarity per row.
    """
    a = actual.reshape(len(actual), -1).astype(np.float64)
    e = expected.reshape(len(expected), -1).astype(np.float64)
    norms = np.linalg.norm(a, axis=1) * np.linalg.norm(e, axis=1)
    return np.einsum("ij,ij->i", a, e) / np.where(norms == 0, 1.0, norms)


def compare_reply(
    kind: ReplyKind, actual: NDArray[np.generic], expected: NDArray[np.generic]
) -> str | None:
    """Compare one decoded raw reply with its reference.

    Args:
        kind: How the reply is compared.
        actual: The reply now, float32.
        expected: The recorded reply.

    Returns:
        Why they differ, or None when they match within the live tolerances.
    """
    if expected.dtype != actual.dtype:
        return f"reference dtype {expected.dtype} != reply {actual.dtype}: {STALE}"
    if expected.shape != actual.shape:
        return (
            f"reply shape {actual.shape} != reference {expected.shape}; "
            f"if the reference is older than the current contract, {STALE}"
        )
    if kind == "embedding":
        similarity = float(cosine_rows(actual[None], expected[None])[0])
        if similarity < MIN_COSINE:
            return f"cosine {similarity:.6f} < {MIN_COSINE}"
        return None
    difference = float(
        np.max(np.abs(actual.astype(np.float64) - expected.astype(np.float64)))
    )
    if difference > SCORE_ATOL:
        return f"max abs difference {difference:.2e} > {SCORE_ATOL}"
    return None


def compare_score_grids(actual: Path, expected: Path) -> list[str]:
    """Compare two score grid files with the live tolerances.

    The values are read in chunks: a full-resolution map is larger than RAM
    once decompressed.

    Args:
        actual: The grid a deployment wrote now.
        expected: The reference grid.

    Returns:
        What differs; empty when they match.
    """
    with np.load(actual) as a, np.load(expected) as e:
        problems = [
            f"{key} differs"
            for key in ("level", "level_size", "cell_size", "mpp")
            if not np.array_equal(a[key], e[key])
        ]
    with _values(actual) as (shape, chunks), _values(expected) as (reference, ref):
        if shape != reference:
            return [*problems, f"values shape {shape} != {reference}"]
        difference = 0.0
        for values, expected_values in zip(chunks, ref, strict=True):
            if not np.array_equal(np.isnan(values), np.isnan(expected_values)):
                return [*problems, "unscored cells differ"]
            difference = max(
                difference,
                float(np.nanmax(np.abs(values - expected_values), initial=0.0)),
            )
    if difference > SCORE_ATOL:
        problems.append(f"values differ by up to {difference:.2e}")
    return problems


@contextmanager
def _values(
    path: Path, chunk: int = 1 << 24
) -> Iterator[tuple[tuple[int, ...], Iterator[NDArray[np.float32]]]]:
    """Stream a score grid's `values` from its npz without decompressing it whole.

    Args:
        path: The score grid file.
        chunk: Values per chunk.

    Yields:
        The array's shape, and its values in flat chunks.
    """
    with zipfile.ZipFile(path) as archive, archive.open("values.npy") as member:
        header = (
            np.lib.format.read_array_header_1_0
            if np.lib.format.read_magic(member) == (1, 0)
            else np.lib.format.read_array_header_2_0
        )
        shape, _, dtype = header(member)
        total = math.prod(shape)

        def chunks() -> Iterator[NDArray[np.float32]]:
            for start in range(0, total, chunk):
                count = min(chunk, total - start)
                yield np.frombuffer(member.read(count * dtype.itemsize), dtype)

        yield shape, chunks()


def compare_embedding_tables(actual: Path, expected: Path) -> list[str]:
    """Compare two embedding tables (HDF5) with the live tolerances.

    Args:
        actual: The table a deployment wrote now.
        expected: The reference table.

    Returns:
        What differs; empty when they match.
    """
    import h5py

    with h5py.File(actual, "r") as a, h5py.File(expected, "r") as e:
        version = a.attrs.get("schema_version")
        reference_version = e.attrs.get("schema_version")
        if reference_version != version:
            return [
                f"reference schema_version {reference_version} != {version}: {STALE}"
            ]
        problems = [
            f"attribute {key} differs"
            for key in sorted(set(a.attrs) | set(e.attrs))
            if not np.array_equal(
                np.asarray(a.attrs.get(key)), np.asarray(e.attrs.get(key))
            )
        ]
        if not np.array_equal(a["coordinates"][()], e["coordinates"][()]):
            problems.append("coordinates differ")
            return problems
        if "features" in a or "features" in e:
            features = e["features"][()]
            if a["features"].shape != features.shape:
                problems.append(
                    f"features shape {a['features'].shape} != {features.shape}"
                )
            elif len(a["features"]):
                cosines = cosine_rows(a["features"][()], features)
                worst = float(cosines.min())
                noisy = int((cosines < MIN_COSINE).sum())
                if worst < COSINE_FLOOR:
                    problems.append(f"lowest row cosine {worst:.6f} < {COSINE_FLOOR}")
                if noisy > MAX_NOISY_ROW_SHARE * len(cosines):
                    problems.append(
                        f"{noisy} of {len(cosines)} rows below cosine {MIN_COSINE}"
                    )
    return problems
