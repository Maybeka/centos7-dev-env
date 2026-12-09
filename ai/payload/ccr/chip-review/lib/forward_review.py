"""Validate prospective observations without promoting them to current defects.

This is structural/evidence validation, not proof of the proposed future need.
All observations originate in completed task envelopes; aggregate JSON is not
an authority. Unknown future plans remain assumptions or questions.
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any, Callable

CATEGORIES = ("forward_risks", "assumptions", "questions")


def validate_forward(manifest: dict, results: list, ledger: dict,
                     prose_error: Callable, snapshot_error: str | None = None) -> dict:
    from review_snapshot import artifact_error

    tasks = {task["id"]: task for task in manifest["tasks"]}
    completed = {row["task_id"] for row in ledger["tasks"] if row["status"] == "completed"}
    brief = manifest.get("review_brief") or {}
    enabled = brief.get("conclusion") == "确认问题加前瞻风险" if brief else manifest["scenario"] in {
        "verification_architecture", "verification_performance"}
    silent = brief.get("interaction") == "静默执行"
    candidates = {key: [] for key in CATEGORIES}
    for result in results:
        if not isinstance(result, dict):
            continue
        for key in CATEGORIES:
            for item in result.get(key, []) if isinstance(result.get(key, []), list) else []:
                if isinstance(item, dict):
                    task_id = result.get("task_id")
                    candidates[key].append({**item, "task_id": task_id if isinstance(task_id, str) else None})
    ids = Counter(item.get("id") for values in candidates.values() for item in values
                  if isinstance(item.get("id"), str))
    output = {key: {"accepted": [], "rejected": []} for key in CATEGORIES}

    # Validate assumptions first, so a rejected assumption cannot support a risk.
    for key in ("assumptions", "questions", "forward_risks"):
        for index, item in enumerate(candidates[key], 1):
            errors = []
            if snapshot_error:
                errors.append(snapshot_error)
            if item.get("task_id") not in completed:
                errors.append("观察所属任务没有有效完成记录")
            identity = item.get("id")
            if not isinstance(identity, str) or not identity.strip() or ids[identity] != 1:
                errors.append("观察 id 必须是本次审查中唯一的非空字符串")
            required = {"forward_risks": ("title", "current_fact", "trigger", "impact", "low_regret_action"),
                        "assumptions": ("statement", "basis"),
                        "questions": ("question", "decision_impact")}[key]
            for field in required:
                if prose_error(item.get(field)):
                    errors.append(f"{field} 必须包含中文说明；英文术语和代码可保留")
            if key == "forward_risks":
                if not enabled:
                    errors.append("审查委托未选择前瞻风险，不扩大审查范围")
                if item.get("status", "prospective") != "prospective":
                    errors.append("前瞻风险不能声明为当前已确认缺陷")
                path = item.get("path")
                task_id = item.get("task_id")
                task = tasks.get(task_id, {}) if isinstance(task_id, str) else {}
                allowed = {p.split(" -> ")[-1] for p in task.get("files", [])}
                if not isinstance(path, str) or path not in allowed:
                    errors.append("风险 path 不在所属任务范围内")
                line = item.get("line")
                count = manifest.get("snapshot", {}).get("files", {}).get(path, {}).get("line_count", 0) if isinstance(path, str) else 0
                if type(line) is not int or not count or not 1 <= line <= count:
                    errors.append("风险 line 不存在于目标快照")
                evidence = item.get("evidence")
                if not isinstance(evidence, list) or not evidence:
                    errors.append("前瞻风险必须有当前事实证据，不要求未来版本存在")
                else:
                    anchor_proven = False
                    snapshot = manifest.get("snapshot")
                    for proof in evidence:
                        if not isinstance(proof, dict) or not isinstance(proof.get("kind"), str) or proof.get("kind") not in {"source", "topology", "ticket", "profile", "test_or_log"}:
                            errors.append("当前事实须提供快照中的 source 或已捕获材料证据")
                        elif not manifest.get("snapshot"):
                            errors.append("当前事实证据未绑定快照")
                        else:
                            error = artifact_error(snapshot, proof)
                            if error:
                                errors.append(error)
                            elif proof["kind"] == "source" and proof.get("line") == line:
                                source = Path(proof["path"])
                                if source.is_absolute() and source.resolve().is_relative_to(snapshot["repository"]):
                                    source = source.resolve().relative_to(snapshot["repository"])
                                if source.as_posix() == path and path in snapshot["files"]:
                                    anchor_proven = True
                        if isinstance(proof, dict) and "detail" in proof and prose_error(proof["detail"]):
                            errors.append("当前事实 evidence detail 必须包含中文说明；英文术语和代码可保留")
                    if not anchor_proven:
                        errors.append("前瞻风险必须引用与风险 path/line 一致的当前源码证据；其他源码或材料只能补充")
                refs = item.get("assumption_ids", [])
                accepted_ids = {row["observation"]["id"] for row in output["assumptions"]["accepted"]}
                if not isinstance(refs, list) or any(not isinstance(ref, str) or ref not in accepted_ids for ref in refs):
                    errors.append("assumption_ids 必须引用本次有效假设")
                question_refs = item.get("question_ids", [])
                question_ids = {row["observation"]["id"] for row in output["questions"]["accepted"]}
                if not isinstance(question_refs, list) or any(not isinstance(ref, str) or ref not in question_ids for ref in question_refs):
                    errors.append("question_ids 必须引用本次有效问题")
            elif key == "assumptions":
                if item.get("status", "unconfirmed") != "unconfirmed":
                    errors.append("假设不能由 agent 自行标为用户已确认；确认须更新委托或材料")
            elif silent:
                errors.append("静默执行不向用户提出交互问题；未知项记录为假设或未确认风险")
            entry = {"index": index, "observation": item}
            if errors:
                entry["reasons"] = errors
            output[key]["rejected" if errors else "accepted"].append(entry)
    return output


def decision_template(validation: dict, digest: Callable) -> dict:
    """Make bindings without pretending to know the human's answer."""
    base = {key: value for key, value in validation.items() if key != "decisions"}
    return {"format": "chip-review-decision-input/v1",
            "manifest_fingerprint": validation["manifest_fingerprint"],
            "validation_fingerprint": digest(base),
            "answers": [{"question_id": entry["observation"]["id"],
                         "answer": "", "recorded_by": "", "source_note": ""}
                        for entry in validation.get("questions", {}).get("accepted", [])]}


def attach_decisions(validation: dict, supplied: Any, digest: Callable, prose_error: Callable) -> dict:
    """Record supplied answer statements; never change technical acceptance.

    Origin metadata is a declaration, not authentication of human consent.
    Replacing an answer does not mutate snapshots or retroactively prove risks.
    """
    template = decision_template(validation, digest)
    if not isinstance(supplied, dict) or any(supplied.get(key) != template[key] for key in
            ("format", "manifest_fingerprint", "validation_fingerprint")):
        raise ValueError("答复记录没有绑定本次 manifest/validation，请重新生成 decisions 模板")
    answers = supplied.get("answers")
    if not isinstance(answers, list):
        raise ValueError("answers 必须是对象数组")
    known = {entry["question_id"] for entry in template["answers"]}
    ids = Counter(item.get("question_id") for item in answers
                  if isinstance(item, dict) and isinstance(item.get("question_id"), str))
    accepted, rejected = [], []
    for index, answer in enumerate(answers, 1):
        errors = []
        if not isinstance(answer, dict):
            errors.append("答复必须是对象")
        else:
            identity = answer.get("question_id")
            if not isinstance(identity, str) or identity not in known or ids[identity] != 1:
                errors.append("question_id 必须指向本次有效问题且不能重复")
            for field in ("answer", "source_note"):
                if prose_error(answer.get(field)):
                    errors.append(f"{field} 必须包含中文说明；英文术语可保留")
            if not isinstance(answer.get("recorded_by"), str) or not answer["recorded_by"].strip():
                errors.append("recorded_by 必须说明记录人；不等同于经过认证的用户身份")
        entry = {"index": index, "answer": answer}
        if errors:
            entry["reasons"] = errors
        (rejected if errors else accepted).append(entry)
    answered = {entry["answer"]["question_id"] for entry in accepted}
    decisions = {"format": "chip-review-decisions/v1", "manifest_fingerprint": template["manifest_fingerprint"],
                 "validation_fingerprint": template["validation_fingerprint"],
                 "accepted": accepted, "rejected": rejected,
                 "unanswered_question_ids": sorted(known - answered),
                 "origin_policy": "supplied-statements-not-authenticated-consent"}
    return {**validation, "decisions": decisions}
