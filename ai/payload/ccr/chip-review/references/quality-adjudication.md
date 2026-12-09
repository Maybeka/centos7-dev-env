# Human quality adjudication

Use only when the user requests review-quality evaluation or a benchmark, not as a mandatory extra step in every review. Human semantic quality and deterministic accepted/read-delivery checks are different.

```sh
chip-review quality-template --tasks ORIGINAL.json --validation gated-validation.json --output human-template.json
chip-review quality-template --tasks ORIGINAL.json --validation gated-validation.json --format html --output human-workbench.html
chip-review quality-assess --tasks ORIGINAL.json --validation gated-validation.json --labels human-adjudication.json --output quality-assessment.json
```

Templates contain only pending judgments. Give the human the fixed source/evidence and template/workbench. Record only actual supplied human decisions; do not fill supported labels, reviewer identity or evidence correctness from your own assessment and call them human labels. The offline HTML exports JSON locally and does not submit it to a service. It is an experimental convenience; its browser interaction has not yet been verified on the locked development host. The JSON/CLI path is tested.

Preserve every candidate and its binding. Users may edit reviewer, source_note, provenance_kind and judgments, not candidates/versions/fingerprints. Each non-pending judgment needs a reason. Separate current defects, conditional risks, unconfirmed assumptions, necessary questions and traceability row classifications. supported for a risk/assumption does not confirm a future user requirement. uncertain is not unsupported. Duplicate judgments refer to a same-category supported candidate and do not create extra true positives. Evidence correctness is independent of semantic support.

The assessment reports decided-candidate support rates and checked-evidence rates, with pending/uncertain/unverified counts. It does **not** compute recall or declare benchmark acceptance; zero candidates are not precision=100%. Real recall requires independent human positives, normal controls, configured before/after fix cases and pre-run thresholds. If those are absent, state the missing gate; do not create ground truth from the model's own output. Source/reviewer fields are consistency/provenance statements, not identity authentication.
