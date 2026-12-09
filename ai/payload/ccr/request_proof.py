"""Verify frozen task delivery from a recorded request."""
import argparse
import hashlib
import json
from pathlib import Path


def fingerprint(value):
    return hashlib.sha256(json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()).hexdigest()


def unique_fields(pairs):
    fields = {}
    for name, value in pairs:
        if name in fields:
            raise ValueError(f"duplicate JSON field: {name}")
        fields[name] = value
    return fields


def proof(manifest, task_id, raw_request, representation=None):
    task, = (item for item in manifest["tasks"] if item["id"] == task_id)
    for value in (manifest, task):
        if value["fingerprint"] != fingerprint({
            key: val for key, val in value.items() if key != "fingerprint"
        }):
            raise ValueError("CCR fingerprint mismatch")

    request = json.loads(raw_request, object_pairs_hook=unique_fields)
    messages = request["messages"]
    source_inputs = json.loads(messages[-1]["content"], object_pairs_hook=unique_fields)
    for field, expected in (
        ("manifest_fingerprint", manifest["fingerprint"]),
        ("task_fingerprint", task["fingerprint"]),
        ("task_id", task_id),
        ("snapshot_id", manifest["snapshot"]["snapshot_id"]),
    ):
        if source_inputs[field] != expected:
            raise ValueError(f"request {field} mismatch")
    if messages[-1]["role"] != "user":
        raise ValueError("source input must be in a user message")
    targets = task["target_sha256"]
    if source_inputs["review_task"] != task or set(source_inputs["files"]) != set(targets):
        raise ValueError("request does not match the allocated task")
    files = {}
    root = Path(manifest["snapshot"]["root"]).resolve(strict=True)
    representations = task.get("input_representations", {})
    for name, expected in targets.items():
        source = (root / name).resolve(strict=True)
        if source.relative_to(root).as_posix() != name:
            raise ValueError(f"invalid frozen source path: {name}")
        raw = source.read_bytes()
        actual = hashlib.sha256(raw).hexdigest()
        if actual != expected:
            raise ValueError(f"frozen source has changed: {name}")
        if name in representations:
            if representation is None:
                from source_representation import representation
            content, contract = representation(name, raw)
            if contract != representations[name] or not contract["complete_interpretation_input"]:
                raise ValueError(f"incomplete document representation: {name}")
        else:
            content = raw.decode("utf-8")
        if source_inputs["files"][name] != content:
            raise ValueError(f"request content mismatch: {name}")
        files[name] = actual
    return {
        "task_id": task_id,
        "manifest_fingerprint": manifest["fingerprint"],
        "task_fingerprint": task["fingerprint"],
        "snapshot_id": manifest["snapshot"]["snapshot_id"],
        "request_sha256": hashlib.sha256(raw_request).hexdigest(),
        "files": files,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("task_id")
    parser.add_argument("request", type=Path)
    parser.add_argument("--verify", type=Path, help="compare with a previously generated proof")
    args = parser.parse_args()
    try:
        manifest = json.loads(args.manifest.read_bytes(), object_pairs_hook=unique_fields)
        calculated = proof(manifest, args.task_id, args.request.read_bytes())
        if args.verify is not None:
            previous = json.loads(args.verify.read_bytes(), object_pairs_hook=unique_fields)
            if previous != calculated:
                raise ValueError("stored proof differs from the recomputed proof")
    except (OSError, ValueError, TypeError, KeyError, IndexError) as error:
        parser.exit(1, f"request proof: {error}\n")
    print(json.dumps(calculated, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
