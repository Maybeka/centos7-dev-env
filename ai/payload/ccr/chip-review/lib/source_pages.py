"""Lossless bounded source projections; pagination never splits review ownership."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from source_representation import representation, RepresentationError

from task_dispatch import build_dispatch, DispatchError

MAX_BYTES = 48 * 1024


def source_page(manifest, ledger, fingerprint, task_id, path, offset=0, limit=12000):
    detail = build_dispatch(manifest, ledger, fingerprint, task_id=task_id)
    task = detail["task"]
    if path not in task["files"]:
        raise DispatchError("source 路径必须是该原始 task 分配的文件")
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise DispatchError("offset 必须是非负 Unicode 字符位置")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 12000:
        raise DispatchError("limit 必须为 1 至 12000 个 Unicode 字符")
    root = Path(manifest["snapshot"]["root"]).resolve()
    source = root / path
    if not source.resolve().is_relative_to(root) or source.is_symlink():
        raise DispatchError("source 必须为冻结快照内的普通文件")
    raw = source.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    if sha != task["target_sha256"].get(path):
        raise DispatchError("source 与原始 task 源码哈希不符")
    try:
        text, view = representation(path, raw)
    except RepresentationError as error:
        raise DispatchError(str(error)) from error
    document = view["kind"] != "utf8-text/v1"
    contract = task.get("input_representations", {}).get(path) if document else None
    if contract is not None and contract != view:
        raise DispatchError("文档表示与原始 task 绑定不一致；需要保留旧记录并重新 prepare")
    if offset > len(text):
        raise DispatchError("offset 超出文件 Unicode 字符长度")
    end = min(len(text), offset + limit)
    while True:
        segments = []
        # Separate output lines stay short even for giant single-line JSON/strings.
        for start in range(offset, end, 256):
            stop = min(end, start + 256)
            segments.append(text[start:stop])
        value = {"format": "chip-review-source-page/v3" if document else "chip-review-source-page/v2",
                 "manifest_fingerprint": manifest["fingerprint"],
                 "task_id": task_id, "task_fingerprint": task["fingerprint"],
                 "snapshot_id": manifest["snapshot"]["snapshot_id"],
                 "path": path, "source_sha256": sha,
                 "cursor_unit": "Unicode characters, not bytes or lines",
                 "total_characters": len(text), "source_bytes": len(raw),
                 "offset": offset, "end": end,
                 "next_offset": end if end < len(text) else None,
                 "line_start": text[:offset].count("\n") + 1,
                 "segments": segments,
                 "policy": "concatenate segments (strings) exactly; offsets derive from string lengths; same owner; not completion or comprehension evidence"}
        if document:
            value["representation"] = view
            value["input_contract"] = "declared" if contract is not None else "legacy_manifest_requires_reprepare"
            value["policy"] = "complete frozen XLSX representation delivery only; all XML plus literal cells; opaque parts prevent complete interpretation; not raw ZIP review, calculation, rendering or comprehension"
        value["fingerprint"] = fingerprint(value)
        if len((json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")) <= MAX_BYTES:
            return value
        if end <= offset + 1:
            raise DispatchError("单字符分页元数据超过输出预算，拒绝截断")
        end = offset + max(1, (end - offset) // 2)
