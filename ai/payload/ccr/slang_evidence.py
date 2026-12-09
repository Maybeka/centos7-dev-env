"""Verify a SlangServer definition response against explicit frozen inputs."""
import hashlib
import json
from pathlib import Path
from urllib.parse import unquote, urlsplit


def digest(value):
    return hashlib.sha256(json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()).hexdigest()


def file_path(root, uri):
    parsed = urlsplit(uri)
    if parsed.scheme != "file" or parsed.netloc not in ("", "localhost") or parsed.query or parsed.fragment:
        raise ValueError("expected a local file URI")
    return Path(unquote(parsed.path)).resolve(strict=True).relative_to(root).as_posix()


def validate(manifest, finding, item, document):
    snapshot = manifest["snapshot"]
    root = Path(snapshot["root"]).resolve(strict=True)
    unsigned = {key: val for key, val in document.items() if key != "evidence_id"}
    if not document["evidence_id"] == item["evidence_id"] == digest(unsigned):
        raise ValueError("evidence digest mismatch")
    if (document["format"], document["method"], document["snapshot_id"],
        document["manifest_fingerprint"], document["task_id"]) != (
        "chip-review-slang-definition/v1", "textDocument/definition", snapshot["snapshot_id"],
        manifest["fingerprint"], finding["task_id"],
    ):
        raise ValueError("evidence belongs to another task or snapshot")
    inputs = document["inputs"]
    for path, expected in inputs.items():
        entry = snapshot["files"][path]
        resolved = (root / path).resolve(strict=True)
        if resolved.relative_to(root).as_posix() != path:
            raise ValueError("input path is not canonical")
        actual = hashlib.sha256(resolved.read_bytes()).hexdigest()
        if actual != expected or entry["sha256"] != expected:
            raise ValueError(f"changed snapshot input: {path}")
    query = document["params"]
    reference = file_path(root, query["textDocument"]["uri"])
    if reference != finding["path"] or reference not in inputs or query["position"]["line"] + 1 != finding["line"]:
        raise ValueError("query does not identify the finding location")
    pointer = item["result_pointer"]
    if not pointer.startswith("/") or not pointer[1:].isascii() or not pointer[1:].isdecimal():
        raise ValueError("invalid definition result pointer")
    result = document["result"][int(pointer[1:])]
    target = file_path(root, result.get("targetUri") or result["uri"])
    if target not in inputs:
        raise ValueError("definition is outside declared compiler inputs")
    position = (result.get("targetSelectionRange") or result["range"])["start"]
    if not 0 <= position["line"] < snapshot["files"][target]["line_count"]:
        raise ValueError("definition position is outside the frozen file")
    return target


def dependency_inputs(manifest, depfile, config_inputs):
    root = Path(manifest["snapshot"]["root"]).resolve(strict=True)
    discovered = {
        (root / name).resolve(strict=True).relative_to(root).as_posix()
        for line in depfile.read_text().splitlines() if (name := line.strip())
    }
    if not discovered:
        raise ValueError("compiler dependency file is empty")
    return sorted(discovered.union(config_inputs))


def make_document(manifest, task_id, capture, inputs):
    task, = (task for task in manifest["tasks"] if task["id"] == task_id)
    snapshot = manifest["snapshot"]
    root = Path(snapshot["root"]).resolve(strict=True)
    reference = file_path(root, capture["params"]["textDocument"]["uri"])
    if reference not in task["target_sha256"]:
        raise ValueError("query file is not assigned to this task")
    document = {
        "format": "chip-review-slang-definition/v1",
        "manifest_fingerprint": manifest["fingerprint"],
        "snapshot_id": snapshot["snapshot_id"],
        "task_id": task_id,
        "method": capture["method"],
        "params": capture["params"],
        "result": capture["result"],
        "inputs": {path: snapshot["files"][path]["sha256"] for path in inputs},
    }
    document["evidence_id"] = digest(document)
    finding = {"task_id": task_id, "path": reference, "line": capture["params"]["position"]["line"] + 1}
    if not document["result"]:
        raise ValueError("definition query returned no evidence")
    for index in range(len(document["result"])):
        validate(manifest, finding, {
            "evidence_id": document["evidence_id"], "result_pointer": f"/{index}",
        }, document)
    return document


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("task")
    parser.add_argument("capture", type=Path)
    parser.add_argument("--input", action="append", required=True, help="snapshot-relative compiler input")
    parser.add_argument("--depfile", type=Path, help="Slang --all-deps output with one path per line")
    args = parser.parse_args()
    try:
        manifest = json.loads(args.manifest.read_bytes())
        inputs = dependency_inputs(manifest, args.depfile, args.input) if args.depfile else args.input
        document = make_document(manifest, args.task, json.loads(args.capture.read_bytes()), inputs)
    except (OSError, ValueError, KeyError, TypeError, IndexError) as error:
        parser.exit(1, f"SlangServer evidence: {error}\n")
    print(json.dumps(document, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
