# Lossless source paging

Use when native read clips characters in a long line, rather than merely stopping between lines.

```sh
chip-review source --tasks ORIGINAL.json --task task-001 --path rtl/top.sv
chip-review source --tasks ORIGINAL.json --task task-001 --path rtl/top.sv --offset 12000
```

Use the actual returned `next_offset`, not the illustrative 12000. Cursor positions count Unicode characters, not bytes or lines. Keep each file and its pages in the same review owner. The immutable source, original manifest/task/snapshot fingerprints and source hash bind every page. A page fingerprint is not the manifest fingerprint.

Each JSON result is at most 48 KiB; source segments contain at most 256 characters so long raw lines do not cause per-line clipping. v2 pages represent segments as strings, not repeated start/end/text objects; derive their character positions by string lengths starting at page.offset. Legacy v1 pages use segment.text. A successful first page is not whole-file coverage. Follow next_offset until null, with no gaps, concatenate all strings exactly, and review the content. Do not use --output as a way to skip reading tool responses.

No page starts a review session or creates completion. Return file_coverage for every assigned path; incomplete reads require an incomplete entry, task failed and an honest reason. Do not claim compiler/runtime evidence from this source projection. If the entire assigned input cannot be retained in context, report that limitation rather than hiding compaction, splitting a file, excluding test vectors or pretending a partial review is complete.

## Frozen XLSX input

Use the same command for an assigned `.xlsx` path. v3 pages have string segments and the same Unicode cursor; concatenate them as exact JSONL source representation. Each meaningful cell retains its address, literal value/type and formula when present. All original XML parts, including comments, relationships and drawing metadata, are delivered as literal text. Formula caches are not recalculated; XML delivery is not visual/rendering or runtime evidence.

New tasks record `input_representations[path]`, its projection hash/size, and raw workbook hash. Grouping counts expanded projection bytes and lines; an oversized workbook remains whole in its owner with `context_exception`. A v3 page with `input_contract: legacy_manifest_requires_reprepare` is preview only: retain the original run and create a new manifest rather than modifying fingerprints or claiming completion against that old task.

Unknown binary ZIP parts are retained with path, hash, size and base64, and listed in `representation.opaque_parts`. They make `complete_interpretation_input: false`. Do not call base64 or raw ZIP delivery semantic review. Keep this workbook in scope, return failed/incomplete with its unsupported parts, and ask for suitable original-format interpretation evidence if it materially affects the review. An authority row inventory, even complete for a selected sheet, does not substitute for full workbook input.
