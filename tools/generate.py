"""Write the catalog JSON Schemas and the reference docs from the code.

Usage: PYTHONPATH=src uv run tools/generate.py [--check]

Writes `catalog/.schemas/`, the schema line at the top of each catalog file
and `docs/reference/`. If the catalog does not load, it still writes the files
that need no catalog (the schemas, schema lines and `formats.md`), so a new
file gets its schema line, then exits 1. With `--check` it writes nothing and
exits 1 if any of them is stale, which `tests/test_generated.py` checks too.
"""

import sys
from pathlib import Path

from model_service.catalog import CatalogInvalid
from model_service.reference import stale, write, write_without_catalog


REPO = Path(__file__).resolve().parents[1]
check = "--check" in sys.argv

try:
    paths = stale(REPO) if check else write(REPO)
except CatalogInvalid as error:
    if check:
        sys.exit(f"The catalog does not load, so nothing was checked:\n{error}")
    for path in write_without_catalog(REPO):
        print(path)
    sys.exit(
        "The catalog does not load, so only the schemas, schema lines and "
        f"formats.md were generated, not the other reference pages:\n{error}"
    )
for path in paths:
    print(path)
if check and paths:
    sys.exit("Stale; run: PYTHONPATH=src uv run tools/generate.py")
