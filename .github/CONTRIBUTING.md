# Contributing to NuGuard

Thanks for contributing. This project accepts issues and pull requests from the community.

## Before You Start

- Read the [Code of Conduct](./CODE_OF_CONDUCT.md).
- For security-sensitive reports, use [SECURITY.md](./SECURITY.md) instead of public issues.
- Check existing issues and pull requests to avoid duplicate work.
- When opening an issue, pick the **Bug Report** or **Feature Request** template
  (`.github/ISSUE_TEMPLATE/`) — each auto-applies the matching `bug`/`enhancement`
  label and ends with a hidden `<!-- issue-type: bug -->` / `<!-- issue-type: feature -->`
  marker for automation; leave it in place.

## Development Setup

```bash
make dev
```

Runs `uv sync --dev` and installs the project with its dev dependencies into a local `.venv`.

## Running Tests, Lint, and Format

Mandatory `make lint` remains scoped to `nuguard/`.
The top-level `tests/` directory contains existing lint
debt and application fixtures that require separate review
before mandatory lint coverage can be expanded.

Contributors should run Ruff on new or modified Python
test files. Review intentional security fixtures individually
rather than applying blanket automatic fixes.

```bash
make test    # uv run pytest tests/ -v
make lint    # ruff check + mypy over nuguard/
make fmt     # ruff format over nuguard/ and tests/
```

Install the pre-commit hooks once so lint/format run automatically on commit:

```bash
make precommit-install
```

Run all pre-commit hooks on demand (e.g. before opening a PR):

```bash
make precommit-run
```

All four checks (`test`, `lint`, `fmt` check, and pre-commit) should pass locally before you open a PR — the [PR Tests](workflows/pr-tests.yml) workflow re-runs lint and type checks on every pull request.

## Public API Schema Snapshot

If you intentionally change a public Pydantic API model, regenerate the committed schema snapshot used by the anti-drift contract test:

```bash
uv run python -c "import json; from tests.contracts.test_public_api_schema_contract import _live_schema_snapshot; open('tests/contracts/public_api.schema.json','w',encoding='utf-8').write(json.dumps(_live_schema_snapshot(), indent=2) + '\\n')"
```

Then verify the contract test passes:

```bash
uv run pytest tests/contracts/test_public_api_schema_contract.py -q
```

Include the updated `tests/contracts/public_api.schema.json` in the same PR as the model change.

## Branch Naming

Branch names are enforced server-side by a repository ruleset — a push that doesn't match is rejected outright, not just flagged in review.

- Format: `feat/<short-description>` or `bug/<short-description>` — lowercase, hyphenated (e.g. `feat/add-pr-templates`, `bug/fix-null-check`).
- **All contributor PRs target `develop`** — both `feat/*` and `bug/*` branches must be opened against `develop`, never `main`.
- Merging `develop` into `main` is reserved for engineering leads.
- `main` and `develop` are exempt from the branch-naming rule.
- Only applies going forward: existing branches that predate the rule aren't affected, and it only blocks *creating* a new non-conforming branch, not pushing further commits to one you already have.

## Pull Request Guidelines

- Keep PRs focused and small enough to review.
- Add or update tests for behavior changes.
- Update docs when user-facing behavior changes.
- Do not include secrets, credentials, or private data.
- Run `make test` and `make lint` locally before opening the PR.
- Opening a PR auto-fills the description from `.github/pull_request_template.md`.
  Check exactly one box under **PR Type** (`Bug fix` or `Feature`) — that checkbox is
  what automation reads to classify the PR, so leave the two lines in place even if
  you trim other sections. Delete the **Root Cause** section for feature PRs.
- All `feat/*` and `bug/*` branches must be opened against `develop`.

Include in the PR description:

- **What** changed
- **Why** it changed
- **How** you validated it (tests run, manual verification steps)

## Commit Guidance

- Use clear, descriptive commit messages.
- Prefer one logical change per commit.

## Release Notes

If your change affects users, include a short note maintainers can reuse in release notes.

## Releases

Contributors do not need to publish packages or create release tags. Repository maintainers
own version selection, release approval, tagging, and publication as described in
[Governance](../documentation/GOVERNANCE.md).

Maintainers should follow the canonical [NuGuard release runbook](../documentation/releasing.md)
for version synchronization, validation, prerelease testing, and production publishing.
