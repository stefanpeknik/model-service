# Review fixes on rationai-test, 2026-12-11

Images `unit-6b0ca5d3` ship the fixes from the code review after
`33d5ff9b`. Among them: blocking stages now run off the runner's event loop,
caller parameters are validated against their schema, one error envelope is
used everywhere, polygons are made valid, the EMPAIA slide is taken from the
admitted job, and `weights_shape` replaces `weights_take`.

## Local results

`uv run pytest`: 757 passed, 1 skipped at `6b0ca5d3`. Ruff, format and mypy
are clean.

## Live results (rationai-infra-test-ns, release `model-service`)

**Deploy.** Revision 63, images `unit-6b0ca5d3`. No execution was queued or
running beforehand. The RayService moved to cluster `model-service-8pwf6`.

**Golden suite.** Run from the harness at `bac25016` (the live tests left the
tree later), against `.cache/golden/refs`:

| Test | First pass | Rerun |
|---|---|---|
| raw route `prostate-classifier-1` | failed | passed, 66 s |
| raw route `prov-gigapath` | failed | passed, 361 s |
| raw route `virchow2` | failed | passed, 37 s |
| run `prostate-heatmap` | passed | |
| run `prov-gigapath-embeddings` | passed | |
| run `virchow2-embeddings` | passed | |
| reference set matches manifest | failed | expected, see below |

- **First pass.** It took 3 h 25 min against 27 min on 2026-12-09. The GPU
  worker pod sat unschedulable for long stretches ("0/51 nodes are available
  ... cannot allocate all claims": no free GPU on the cluster), so the raw
  route calls timed out. The pipeline runs waited and passed. Once a GPU was
  free, the three raw routes passed on rerun.
- **Manifest.** The two `runs/prostate-heatmap` references were rewritten to
  `score_grid` v2 on 2026-12-09; the old harness's manifest still holds their
  v1 hashes. Their contents match the live output, which the run test checks.

**EPISeg.** One `episeg-heatmap` run on
`67df0411-395d-5d73-9c2f-3e0ffef45491.mrxs`, synchronous `/run`, weights digest
`b551a4006f55`: 655 s, `score_grid` v2. The map is bit-identical to the
2026-12-09 run, NaN pattern included, compared in streamed chunks. The first
copy out of the pod came through `oc exec` truncated (209.8 of 213.0 MB) as the
connection to the cluster API timed out; a second copy matched the pod's
sha256.

**EMPAIA.** Not exercised; the slide input change is covered by the local
suite only.

**GPU.** The GPU worker scaled down after the runs; at 07:57 no
`gpu-workers` pod remained.

The map is kept in `.cache/golden/refs-episeg/runs-episeg-6b0ca5d3/`.
