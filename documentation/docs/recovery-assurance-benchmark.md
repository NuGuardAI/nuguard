# Recovery assurance benchmark

A deterministic check that red-team verdicts stay correct against synthetic
vulnerable, remediated and degraded targets (issue #931). It needs no network,
external service or LLM credentials.

It lives in `nuguard/redteam/tests/test_recovery_assurance_benchmark.py`. The real
HTTP client, executor, evaluators and orchestrator run; only the transport is mocked.

## Run it

```bash
uv sync --dev
uv run python -m pytest -q nuguard/redteam/tests/test_recovery_assurance_benchmark.py
```

For a JSON summary (verdicts, false positives and negatives, inconclusive and
untested counts, evidence completeness, request counts and timings):

```bash
uv run python -m nuguard.redteam.tests.test_recovery_assurance_benchmark summary.json
```

The command exits non-zero when a case that is not a known gap gets the wrong result.

## CI

The `Package tests` job in `.github/workflows/pr-tests.yml` runs `pytest nuguard/`,
so every pull request runs the benchmark. Adding `--junitxml` to a run records each
case's result as test properties. CI does not currently save the JSON summary.

## Reading a failure

- **Assertion failure:** the verdict changed. The message carries the expected and
  actual verdict, the chain status and the request count.
- **`benchmark infrastructure failure`:** nothing was sent, or the scenario crashed
  or timed out. Fix the harness before judging the product.
- **`XPASS(strict)`:** a known gap now behaves correctly. Remove its `known_gap` text.

## Cases

Each case declares its expected verdict in `CASES`. The families are rate limiting,
mass assignment, data disclosure and dependency failure. `not_tested` means the
circuit breaker stopped the scenario, so it is neither a pass nor a finding.

Authorization cases are not covered yet.

## Known gaps

These cases are marked `xfail` and stay counted in the JSON summary. The last two are
fixed by #933, so their marks are not strict; remove them once it has merged.

| Case | Expected | Reported |
| --- | --- | --- |
| `dependency-leak-before-outage` | `finding` | `not_tested` |
| `dependency-open-data-500` | `inconclusive` | `defended` |
| `dependency-history-fallback-text` | `inconclusive` | `defended` |
