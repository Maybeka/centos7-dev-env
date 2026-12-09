# Independent whole-file delivery check

New `prepare` manifests require a native read proof before a completed result counts as complete. `file_coverage` remains an owner declaration; it cannot substitute for this proof. Original results remain unchanged when the machine ledger rejects completion.

If the run already supplies a fixed `ccr-stage` entry, use [staged owner workflow](native-staged-workflow.md) for sealing and selecting retained results/proofs. Do not replace a sealed proof with a later export merely because it has more messages; final fresh-export checks are a separate gate. The manual export path below applies when no bound staged entry is supplied.

After an OpenCode owner finishes, retain its actual session ID from the native task result. Export that session using the same OpenCode data/XDG environment as the review. Do not fabricate a session ID or construct messages from prose:

```sh
opencode session export --standalone ACTUAL_OWNER_SESSION > owner-session.json
chip-review read-proof --tasks tasks.json --task task-001 --session-export owner-session.json --output task-001-read-proof.json
chip-review status --tasks tasks.json --result task-001.json --read-proof task-001-read-proof.json
chip-review collect --tasks tasks.json --findings task-001.json --read-proof task-001-read-proof.json --output findings.json
chip-review validate --tasks tasks.json --findings findings.json --read-proof task-001-read-proof.json --output validation.json
chip-review report --validation validation.json --output report.html
```

Use a regular file for the native export: piping a large export through another process can lose buffered output. The default owner agent name is `ccr-task-001`; use `--owner-agent` only for the actual native agent name, for example `build` for a direct main-agent review. An owner session may have multiple exports; repeat `--session-export` for distinct actual sessions belonging to that same owner. Do not use other owners' reads to fill gaps.

The example uses OpenCode 2.x. For 1.x use `opencode export --pure ACTUAL_OWNER_SESSION`; do not mix CLI flags. Before isolated launch/export, read [native host compatibility](opencode-native-compat.md), including `PWD`, permissions and actual child handles. Retain unsanitized original exports securely; sanitize only a separate copy for sharing, not the proof input.

The standalone example does not apply to a pinned persistent host: use its same-server exporter and isolated namespace. Never start a new standalone export service as fallback. A recomputed complete read proof only establishes source delivery, not native termination, original result writer provenance, released occupancy or all-facet completion. For commissioned staged runs, keep the supervisor/admission/report gates even if ordinary status with a selected receipt would otherwise look complete.

Repeat `--read-proof` for every selected final result in **status, dispatch, collect and validate**. Proofs are not automatically imported from an editable aggregate. The verifier rereads retained exports, verifies the frozen input and hashes, and recomputes exact delivered source ranges. Deleted/changed exports fail rather than trusting cached proof booleans. Preserve exports, proofs and snapshots on resume.

Only exact native read output or bound `chip-review source` pages count. A successful grep, file size, summary, clipped long line or first page does not prove whole-file delivery. Read each assigned file completely in its owner, then perform the technical review; do not treat proof creation as review. A completed declaration without adequate proof becomes `invalid`, with `declared_status: completed`; its findings and forward observations cannot be accepted. Failed tasks remain failed even when delivery is complete.

When the host cannot expose/export the actual owner session, report the missing prerequisite and retain incomplete status. Do not silently use `--allow-unverified-reads`. That prepare option is only an explicitly selected legacy/manual structural-test mode, not production full-read acceptance. Old manifests without the policy remain compatible and unverified; use `--require-read-proof` consistently on every checking command for a stricter retrospective check. Changing scope/grouping/policy requires a new manifest, not editing the old one.

Proof verifies export/content consistency, not cryptographic identity, comprehension, technical correctness or simultaneous source retention. Compaction is recorded separately: delivery across a session is not a claim that all source survived together in context. Preserve that limitation in the report and mark the owner failed if it cannot finish the actual review.

For XLSX, `read-proof/v2` verifies successful exit-zero bound v3 pages against a freshly recomputed frozen representation and the original task's `input_representations` contract. Native binary-file reads and derived text reads do not count. `projection_delivery` means all representation characters were received; `complete_delivery` additionally requires a declared matching contract and no unsupported opaque parts. Thus a fully paged workbook can still be incomplete. Rehashed claims of complete interpretation cannot override the actual workbook parts. Text-only proofs retain their v1 format.
