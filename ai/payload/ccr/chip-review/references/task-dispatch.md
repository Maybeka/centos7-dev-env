# Checked task dispatch

Use dispatch when the full manifest is too large for the host read tool or the primary's context. It verifies original manifest/task bindings, recomputes the completion ledger from selected result envelopes and checks the stored snapshot. It does not review code or launch agents.

```sh
chip-review dispatch --tasks tasks.json --limit 20 --output index-0.json
chip-review dispatch --tasks tasks.json --task task-001 --output task-001-input.json
```

Index output is `chip-review-task-index/v1`, bounded to 48 KiB and up to the requested 1–200 rows (default 20). If the byte cap limits the page, the next offset accounts only for actual returned rows; follow `next_offset` until null. Do not interpret the first page as all tasks. Each index row is a summary, not a file inventory; retrieve the complete task object before review.

On resume, repeat the same selected final result inputs in every query:

```sh
chip-review dispatch --tasks tasks.json --result task-001-result.json --limit 20 --output index-0.json
chip-review dispatch --tasks tasks.json --result task-001-result.json --offset 20 --expect-ledger '<ledger_fingerprint>' --output index-20.json
chip-review dispatch --tasks tasks.json --result task-001-result.json --task task-002 --expect-ledger '<ledger_fingerprint>' --output task-002-input.json
```

Use the actual `next_offset`, not a hardcoded 20, and the `ledger_fingerprint` from the first page. If a result arrives/changes, query a new index with the updated selected final results; old offsets are not stable across queues. Duplicate, invalid, stale or unknown envelopes must be resolved before dispatch. Failed/skipped tasks remain pending with their reason; this is not automatic permission for unlimited retries.

`--all-tasks` lists the inventory including completed records for accounting; it is not a rescheduling queue. `--task` rejects completed/unknown tasks. A queue exhausted after successful results returns zero remaining tasks, not a new review. Empty indexes without completed results do not prove work completed.

Task detail is `chip-review-task-dispatch/v1`: `task` is the complete original task, including every file, diff, rules, evidence thresholds, context_exception and task fingerprint. It keeps background/brief and original selection context, but omits unrelated snapshot file metadata. It is not byte-truncated by CCR. If the host truncates the output, write the detail to a file and continue read offsets until the whole detail and assigned source files are read in the same owner session. Do not split an oversized file or claim an unread range was reviewed.

`result_template` copies only immutable manifest/task bindings, every assigned path and its original hash. It deliberately has an empty reviewer, failed status and incomplete coverage; submitting it unchanged is invalid, not a zero-finding review. Use it to avoid reconstructing envelope metadata, then fill actual conclusions and coverage. No template is written as a task result and no ledger state changes. Keep independent native read proofs and normal evidence/validation gates. Old dispatch details without this optional field remain usable through the result schema.

Envelope `manifest_fingerprint` comes from `original_manifest_fingerprint`; `task_fingerprint` comes from `task.fingerprint`. The projection's own `fingerprint` identifies the view, not either of those fields. All CLI checks/compiler evidence use `original_manifest` as `--tasks` and the original repository for `--repo`; source inspection uses only `snapshot.root`. Preserve the entire snapshot, even though the index omits its map. Hashes establish consistency, not authenticated provenance or technical correctness.

Example child instruction: review the single assigned task from this dispatch detail, using its frozen snapshot and necessary nearby source; return one bound Chinese-first result envelope to its assigned output path. Do not read old sibling reports or other owner outputs. Parent schedules at most three children progressively, checks status and finally collects/validates against the original manifest. A checked projection, a listed task, or a successful source read is not by itself a completed technical review.
