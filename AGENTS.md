# Project context

Model-service runs **models** and whole-slide **pipelines**, both YAML
files in `catalog/` built from **components** in `src/components/`.
`src/model_service/` is the plumbing that loads, checks and runs them. Start at
[docs/architecture/overview.md](docs/architecture/overview.md); terms are in
[docs/glossary.md](docs/glossary.md).

- Adding or changing a model file: follow
  [docs/guides/adding-models.md](docs/guides/adding-models.md).
- Adding or changing a pipeline file, or its `providers.empaia`: follow
  [docs/guides/adding-pipelines.md](docs/guides/adding-pipelines.md).
- Writing or changing a component or a data format: follow
  [docs/guides/writing-components.md](docs/guides/writing-components.md).
- Looking up a component's options, a model, a pipeline or a format:
  read `docs/reference/`. It is generated; after changing components,
  `src/components/value_types/` or `catalog/`, run
  `PYTHONPATH=src uv run tools/generate.py` and commit what it writes
  (`tests/test_generated.py` fails until you do).
- Checking catalog files: `uv run pytest tests/catalog`. Before deploying a
  component or catalog change, run the whole suite: `uv run pytest`.

The dated `docs/operations/` records describe earlier designs and the plans
that replaced them. They are records, not instructions.

Keep documentation aligned with changes. Record live validation separately from
local test results, in a dated file under `docs/operations/`.

Keep Git changes local; never push. Runtime operations need authorization for
the active task, not merely a command copied from an old runbook. Preserve
unrelated work.

Use `uv` for Python and keep its cache in `.cache/uv`, never `/tmp`. Prepare
`.venv` with `uv sync` when needed. Keep credential files and their contents out
of documentation and tool output.

## Code shape

Defaults, not absolutes: where one doesn't fit, the exception carries its
reason in a guard or a one-line comment.

- A type with variants answers for itself: give each variant the method the
  callers need, so callers never ask which variant they hold. `isinstance`
  belongs at untyped boundaries (raw YAML, JSON, HTTP), on primitive unions,
  and in the one place that narrows to a variant's own fields.
- Lookups keep their types (`Slot[K]` gives a `K`). A `cast`, `getattr` by
  name, `hasattr` or `type: ignore` after a lookup means the type was lost
  upstream; fix it there.
- A string names something the code checks (declared context and frame
  fields, keys at a process boundary). A string that picks behaviour becomes a
  parameter, an enum or a method.
- Index `[0]` where position is the meaning (a queue's head, the channel axis,
  a batch of one), beside the guard that makes it safe; otherwise unpack or
  name it.
- Control flow repeated across sites moves to one place: an exception
  handler, a method, a helper. A generic function grows no flag for one
  caller; that caller gets its own function.
- Structured input is parsed by a pydantic model, not checked field by field.
- Dead code found on the way is deleted in the same change.
