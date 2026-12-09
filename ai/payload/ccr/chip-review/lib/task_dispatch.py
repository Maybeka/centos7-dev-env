"""Checked projections for bounded orchestration, never replacement manifests."""
from __future__ import annotations

import copy
import json
from typing import Callable

from review_snapshot import verify, SnapshotError

INDEX_BYTES = 48 * 1024


class DispatchError(ValueError):
    pass


def result_template(manifest: dict, task: dict) -> dict:
    """Copy immutable bindings only; no review, coverage or success assertion."""
    return {"format": "chip-review-task-result/v2",
            "manifest_fingerprint": manifest["fingerprint"],
            "task_id": task["id"], "task_fingerprint": task["fingerprint"],
            "reviewer": "", "status": "failed",
            "reason": "尚未提交实际审查结论；此草稿不是完成记录。",
            "findings": [],
            "file_coverage": {path.split(" -> ")[-1]: {
                "status": "incomplete",
                "source_sha256": task.get("target_sha256", {}).get(path.split(" -> ")[-1]),
                "reason": "尚未由审查执行者声明完整审查。"} for path in task["files"]}}


def build_dispatch(manifest: dict, ledger: dict, fingerprint: Callable,
                   task_id: str | None = None, offset: int = 0, limit: int = 20,
                   expect_ledger: str | None = None, all_tasks: bool = False,
                   original_manifest: str | None = None) -> dict:
    """The caller must recompute ledger from the original result envelopes."""
    if manifest.get("format") != "chip-review-tasks/v2" or not isinstance(manifest.get("snapshot"), dict):
        raise DispatchError("dispatch 需要原始 v2 manifest 和完整 snapshot；不能使用任务投影或旧裸结果")
    snapshot = manifest["snapshot"]
    try:
        verify(snapshot)
        if (snapshot["repository"], snapshot["vcs"], snapshot["revision"]) != (manifest["repository"], manifest["vcs"], manifest["resolved_target"]):
            raise SnapshotError("快照与任务的项目/版本绑定不一致")
    except (SnapshotError, OSError, KeyError) as error:
        raise DispatchError(str(error)) from error
    if ledger["invalid_results"] or ledger["counts"]["invalid"]:
        raise DispatchError("续审输入有无效、重复或过期结果；先明确每 task 的有效最终信封")
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise DispatchError("offset 必须为非负整数")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
        raise DispatchError("limit 必须为 1 至 200")
    if task_id and (all_tasks or offset != 0):
        raise DispatchError("--task 不能与 --all-tasks 或非零 --offset 混用")
    ledger_id = fingerprint({"manifest_fingerprint": manifest["fingerprint"], "completion": ledger})
    if expect_ledger is not None and expect_ledger != ledger_id:
        raise DispatchError("ledger fingerprint 已改变；重新取得分页索引，不能继续使用旧 offset/队列")
    by_id = {task["id"]: task for task in manifest["tasks"]}
    statuses = {row["task_id"]: row for row in ledger["tasks"]}
    queue = [task for task in manifest["tasks"] if all_tasks or statuses[task["id"]]["status"] != "completed"]
    inventory = manifest.get("project_inventory", {})
    scope = {key: copy.deepcopy(manifest.get(key)) for key in ("scenario", "scenario_title", "vcs", "resolved_target", "full_scan_limits")}
    scope.update({"include_pattern_count": len(manifest.get("include_patterns", [])),
                  "include_patterns_fingerprint": fingerprint(manifest.get("include_patterns", [])),
                  "project_inventory": {key: copy.deepcopy(inventory[key]) for key in ("file_count", "source_line_count", "source_byte_count", "roles") if key in inventory}})
    common = {"original_manifest_fingerprint": manifest["fingerprint"],
              "repository": manifest["repository"],
              "ledger_fingerprint": ledger_id, "snapshot": {"root": snapshot["root"], "snapshot_id": snapshot["snapshot_id"]},
              "scope": scope, "completion_status": ledger["status"], "completion_counts": copy.deepcopy(ledger["counts"]),
              "total_task_count": len(manifest["tasks"]), "remaining_task_count": len(ledger["remaining_task_ids"]),
              "policy": "projection-only; collect/validate/evidence use original manifest; no task/code splitting or implied review completion"}
    if original_manifest is not None:
        common["original_manifest"] = original_manifest
    if task_id:
        if task_id not in by_id:
            raise DispatchError(f"未知 task：{task_id}")
        if statuses[task_id]["status"] == "completed":
            raise DispatchError("该 task 已完成；不应再次调度。汇总使用选定原结果")
        value = {"format": "chip-review-task-dispatch/v1", **common,
                 "task_status": statuses[task_id]["status"], "previous_reason": statuses[task_id]["reason"],
                 "task": copy.deepcopy(by_id[task_id]), "background": manifest.get("background", ""),
                 "review_brief": copy.deepcopy(manifest.get("review_brief")),
                 "include_patterns": copy.deepcopy(manifest.get("include_patterns", [])),
                 "result_template": result_template(manifest, by_id[task_id]),
                 "result_template_policy": "仅复制原绑定和全部文件哈希；reviewer为空、覆盖incomplete，"
                     "直接提交不会通过。由实际owner填写审查结论，不自动写出结果、证明读取或修改账本。"}
    else:
        if offset > len(queue):
            raise DispatchError("offset 超出当前队列；重新取得索引并核对 ledger fingerprint")
        rows = []
        value = {"format": "chip-review-task-index/v1", **common,
                 "selection": "all-tasks" if all_tasks else "remaining-only", "queue_total": len(queue),
                 "offset": offset, "requested_limit": limit, "index_byte_budget": INDEX_BYTES,
                 "tasks": rows, "next_offset": None, "fingerprint": "0" * 64}
        for task in queue[offset:offset + limit]:
            row = {"task_id": task["id"], "task_fingerprint": task["fingerprint"],
                   "group": task["group"], "file_count": len(task["files"]),
                   "estimated_source_lines": task["estimated_source_lines"],
                   "estimated_source_bytes": task.get("estimated_source_bytes"),
                   "has_context_exception": bool(task.get("context_exception")), "status": statuses[task["id"]]["status"]}
            rows.append(row)
            candidate_next = offset + len(rows)
            value["next_offset"] = candidate_next if candidate_next < len(queue) else None
            if len((json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")) > INDEX_BYTES:
                rows.pop()
                candidate_next = offset + len(rows)
                value["next_offset"] = candidate_next if candidate_next < len(queue) else None
                if not rows:
                    raise DispatchError("单条任务索引或公共范围元数据超过输出预算；不能静默截断")
                break
        value["returned_count"] = len(rows)
        # Include returned_count in the budget too; remove final rows, never cut fields.
        while len((json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")) > INDEX_BYTES:
            if not rows:
                raise DispatchError("公共索引元数据超过输出预算")
            rows.pop()
            value["returned_count"] = len(rows)
            value["next_offset"] = offset + len(rows)
        if queue[offset:] and not rows:
            raise DispatchError("无法在索引预算内返回一条任务；不能生成零进度分页")
    value.pop("fingerprint", None)
    value["fingerprint"] = fingerprint(value)
    return value
