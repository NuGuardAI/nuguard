# Fixture consumer audit

Compared the reviewed branch with `develop` at
`a2a31d98`, using identical pytest configuration and environment:

- `pytest tests/ --collect-only -q`: **3,519 node IDs on each tree**, identical sets;
  no added or removed Python tests. The fixture contains Go, not Python test files.
- `tests/apps/prepublish-sanity.sh`: unchanged explicit APP_RUNS list; agent-desk is
  not added to this live/stub pipeline and does not change its app count.
- `.github/workflows/nuguard-pipeline-e2e.yml`: unchanged explicit app matrix;
  the existing six app jobs are unaffected.
- `tests/sbom/test_public_api_smoke.py`: three explicit source directories, none
  pointing to the new fixture. Semgrep Go tests read their own `_FIXTURES` directory.
- `scripts/cleanup-codespace.sh`: the broad `find tests/apps` consumer matches only
  `*/reports/*.log`; this fixture's evidence `.txt` and summary JSON do not match.
- `pyproject.toml`: wheel contents use `packages = ["nuguard"]` and build exclusion
  `/tests`; this fixture is not included in the distributed Python wheel.

Audit used tracked references to `tests/apps`, glob/rglob/walk/find consumers,
explicit workflow matrices and before/after pytest collection. An intentional scan
whose source is the entire repository would naturally include new Go source; this
is not a claim that such a scan's SBOM count remains unchanged.

The dedicated fixture workflow now triggers only on its fixture or workflow file,
and runs the graph package once with `-v`. It never invokes the SBOM generator.
