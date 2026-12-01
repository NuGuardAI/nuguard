# Source and assessment boundary

- Upstream: https://github.com/huabeitech/agent-desk
- Pinned commit: `0dde5e036d34e039a0c078a58737323d85d94669`
- Copy date: 2026-11-26; Apache-2.0 LICENSE retained unchanged.
- Original commit `fb137f2141259cde9c057056f542e7ddd16a1644` copied `cmd/`,
  `internal/`, `config/`, go.mod/go.sum, LICENSE, both READMEs and .env.example.
  All 609 original files match upstream bytes; see `evidence/VENDOR_VERIFICATION.md`.
- Both frontend applications, upstream CI and repository metadata are excluded.

## Local changes and pruning

1. Removed README_ZH.md, cmd/enums, cmd/generator, cmd/testdata (including seeds),
   and the standalone cmd/migration command. They are not needed by the selected
   graph controls or server build, both of which were rerun after removal.
2. Retained `internal/migration`: `internal/bootstrap/migration.go` imports it,
   and the retained server build requires it. Runtime services/authorization paths
   are preserved so this remains a representative backend rather than a rewritten toy.
3. Added `web/embed.go`, an empty filesystem adapter for the backend's static-asset
   import; it is not a vendored frontend and changes no API/authentication behavior.
4. Added focused direct Go service/graph controls, marked `NuGuard fixture:`, plus
   SOURCE/EXPECTED_SBOM/DISCREPANCIES/FINDINGS and captured deterministic output.
5. Replaced the full historical SBOM with `evidence/first-scan-summary.json`, which
   preserves its SHA-256, byte length, node/edge/type counts and scan/source pins.
   The first-scan hypotheses remain historical; they were not rewritten after scanning.
6. Added a dedicated no-model Go-control/build workflow outside the existing e2e
   matrix; removed the duplicate test invocation and unrelated SBOM path trigger.
   See `evidence/CONSUMER_AUDIT.md` for the collection and glob-impact check.

No upstream ownership or confirmation checks are weakened. Controls/build require
no model endpoint. Runtime migrations are not exercised by the direct graph tests.
