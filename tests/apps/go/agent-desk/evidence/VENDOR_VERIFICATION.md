# Original-copy verification

Compared the original fixture commit, before any pruning or local adapter changes,
against the selected paths exported from the upstream pinned Git object.

- Upstream: `0dde5e036d34e039a0c078a58737323d85d94669`
- Copy commit: `fb137f2141259cde9c057056f542e7ddd16a1644`
- Compared: **609 files, 596 Go files, 3,006,832 bytes**.
- `diff -r upstream copy/tests/apps/go/agent-desk`: **exit 0, no output**.

Reproduction from separate clones containing those commits:

```sh
mkdir -p /tmp/vendor-proof/upstream /tmp/vendor-proof/copy
git -C /path/to/agent-desk archive 0dde5e036d34e039a0c078a58737323d85d94669 \
  cmd internal config go.mod go.sum LICENSE README.md README_ZH.md .env.example \
  | tar -x -C /tmp/vendor-proof/upstream
git -C /path/to/nuguard archive fb137f2141259cde9c057056f542e7ddd16a1644 \
  tests/apps/go/agent-desk | tar -x -C /tmp/vendor-proof/copy
diff -r /tmp/vendor-proof/upstream /tmp/vendor-proof/copy/tests/apps/go/agent-desk
```

Later commits deliberately remove unused files; this result concerns the original
copy commit, not a claim that the final fixture contains the complete upstream tree.
