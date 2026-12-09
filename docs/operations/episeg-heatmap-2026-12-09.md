# EPISeg heatmaps on rationai-test, 2026-12-09

The first whole-slide `episeg-heatmap` runs. Images `unit-33d5ff9b` ship
commits `56878a47` (EPISeg's `score_map`, `stitch` on ratiopath's
`uncovered_as_nan`, `score_grid` v2) and `ef07d4e0` (the ruff import rule).

## What failed before

Revision 57 (`unit-37edd9a1`) could not run the pipeline:

- Every EPISeg tile failed its output check: the graph returns `(N, 1024, 1024)`
  and the catalog declared `(1, 1024, 1024)` per tile, with no transform adding
  the channel. A temporary patch loaded a copy of the weights with an appended
  `Unsqueeze`; it was never committed and is gone.
- With that patch, Ray's memory monitor killed the pipeline runner at about
  9.1 GB of the CPU worker's 10 GiB: twice on 67df0411 after about 100 s, and
  after 49 s with a 20,000 px region. The map covers the whole level, so the
  region did not shrink it. Three whole-map arrays were built in RAM at the end:
  ratiopath's `overlap_counter.clip(min=1)` in `finalize` (8.6 GiB on
  67df0411), `stitch`'s `counts == 0` (4.3 GiB) and the writer's `scored` mask
  (8.6 GiB). The memory-mapped map itself is page cache, which Ray does not count.

## Local results

- `uv run pytest`: 747 passed, 8 skipped, at `56878a47` alone and at
  `33d5ff9b`.
- `stitch` and the writer driven on a synthetic grid of 67df0411's full size
  (1 x 102,400 x 45,056 cells, 5,576 random tiles) in a 10 GiB cgroup: anonymous
  memory peaked at 0.28 GiB, against 2.3 GiB for a quarter of that area before
  the change. Page cache filled the cgroup and was reclaimed; nothing was killed.

## Live results (rationai-infra-test-ns, release `model-service`)

**Deploy.** Revision 58, images `unit-33d5ff9b`. No execution was queued or
running beforehand, so no stored `score_grid` v1 file was pending. The
RayService moved to cluster `model-service-w4srg`.

**Runs.** `episeg-heatmap` twice on `67df0411-395d-5d73-9c2f-3e0ffef45491.mrxs`,
synchronous `/run`, weights `mlflow-artifacts:/215/da00…/model.onnx` unmodified
(digest `b551a4006f55`):

| Run | Wall time | Note |
|---|---|---|
| 1 | 2,161 s | includes about 28 min building the TensorRT engine |
| 2 | 304 s | engine cached |

The runner's stage log for run 2, stages overlapping:

| Stage | Calls | Total |
|---|---|---|
| tissue_otsu | 1 | 0.7 s |
| tiles | 17,313 keys | 75.1 s |
| episeg-1 | 760 batches, 439 ms each | 333.8 s |
| stitch | 761 calls | 137.7 s |
| output (npz, deflate) | 1 | 108.0 s |
| whole pipeline | | 301.5 s |

- **Memory.** The CPU worker's anonymous memory, sampled every 10 s, peaked at
  1.09 GiB; its cgroup sat at the 10 GiB limit with up to 8.8 GiB of page cache
  and was not killed.
- **Output.** A 213 MB npz: `values` (1, 102,400, 45,056) float32, NaN in the
  94.3% of cells no tile covered, at level 1 (0.486 µm/px), cell size 1.
- **Repeatability.** The two maps are bit-identical, NaN pattern included,
  compared in streamed chunks.
- **GPU.** The GPU worker scaled down after the runs; at 17:44 CET no
  `gpu-workers` pod remained.

The maps are kept in `.cache/golden/refs-episeg/runs-episeg*/`, beside the raw
references of 2026-12-08.

## Limits found

- **Temp volume.** The memory maps take 6 B per level pixel on the CPU worker's
  32 GiB temp volume: 25.8 GiB for 67df0411, 48.6 GiB for 97b654fd, which
  therefore cannot run here. This is a platform limit; a region does not help.
- **Reading a map back.** `np.load` decompresses the whole `values` array:
  17 GiB for 67df0411. `tests/live/golden.py`'s `compare_score_grids` does
  that, and running it here exhausted the workstation's memory; it now reads
  `values` in chunks. Nothing in the deployed path reads EPISeg's file today.

## Not checked live

- The raw route against the 2026-12-08 raw references: it needs a GPU slice
  again, and those references already passed their repeatability run.
- 97b654fd, for the temp-volume limit above.
- Publishing an EPISeg map to EMPAIA: the pipeline has no `providers.empaia`.
