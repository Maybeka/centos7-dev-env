"""Bounded JUnit conversion. Outcomes come from raw XML, not model summaries.

This supports testsuite/testsuites with recorded revision/config properties and
unique testcase selectors. It is not a universal simulator-log adapter.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import xml.etree.ElementTree as ET

from review_snapshot import canonical_hash

MAX_INPUT = 16 * 1024 * 1024
MAX_CASES = 100_000


class RunArtifactError(ValueError):
    pass


def bounded_read(path: Path) -> bytes:
    with path.open("rb") as stream:
        data = stream.read(MAX_INPUT + 1)
    if len(data) > MAX_INPUT:
        raise RunArtifactError("运行制品超过 16 MiB 明确读取上限")
    return data


def local(tag):
    return tag.rsplit("}", 1)[-1]


def properties(node):
    result = {}
    for group in node:
        if local(group.tag) != "properties":
            continue
        for prop in group:
            if local(prop.tag) != "property":
                continue
            name = prop.get("name")
            if not name or name in result:
                raise RunArtifactError("JUnit properties 名称缺失或重复")
            result[name] = prop.get("value", prop.text or "")
    return result


def parse_junit(data: bytes, mapping: dict | None = None) -> dict:
    if len(data) > MAX_INPUT:
        raise RunArtifactError("JUnit 输入超过读取上限")
    upper = data.replace(b"\x00", b"").upper()
    if re.search(br"<!\s*(DOCTYPE|ENTITY)", upper):
        raise RunArtifactError("JUnit 不允许 DTD/entity")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as error:
        raise RunArtifactError("无效 JUnit XML") from error
    if local(root.tag) not in {"testsuite", "testsuites"}:
        raise RunArtifactError("JUnit 根节点必须为 testsuite/testsuites")
    ids = {}
    if mapping is not None:
        if not isinstance(mapping, dict) or mapping.get("format") != "chip-review-junit-id-map/v1" or not isinstance(mapping.get("testcases"), list):
            raise RunArtifactError("需要显式 JUnit testcase ID 映射格式")
        for row in mapping["testcases"]:
            if not isinstance(row, dict) or not isinstance(row.get("classname"), str) or not isinstance(row.get("name"), str) or not row["name"] or not isinstance(row.get("id"), str) or not row["id"].strip():
                raise RunArtifactError("JUnit ID 映射条目不合法")
            selector = (row["classname"], row["name"])
            if selector in ids:
                raise RunArtifactError("JUnit ID 映射存在重复 selector")
            ids[selector] = row["id"]
    cases = []
    selectors = set()
    used_ids = set()
    contexts = []
    stack = [(root, {}, 0)]
    while stack:
        node, inherited, depth = stack.pop()
        if depth > 64:
            raise RunArtifactError("JUnit XML 层次超过 64")
        tag = local(node.tag)
        if tag in {"testsuite", "testsuites"}:
            current = dict(inherited)
            for key, value in properties(node).items():
                if key in {"run_revision", "run_configuration", "run_input_sha256"} and key in current and current[key] != value:
                    raise RunArtifactError("JUnit 继承的版本/配置属性冲突")
                current[key] = value
            if node.get("tests") is not None:
                try:
                    declared = int(node.get("tests"))
                except ValueError as error:
                    raise RunArtifactError("JUnit tests 计数不是整数") from error
                if declared < 0 or declared != sum(local(item.tag) == "testcase" for item in node.iter()):
                    raise RunArtifactError("JUnit tests 计数与实际 testcase 节点不符")
            for attribute, element in (("failures", "failure"), ("errors", "error"), ("skipped", "skipped")):
                if node.get(attribute) is not None:
                    try:
                        declared = int(node.get(attribute))
                    except ValueError as error:
                        raise RunArtifactError("JUnit outcome 计数不是整数") from error
                    actual = sum(any(local(child.tag) == element for child in item) for item in node.iter() if local(item.tag) == "testcase")
                    if declared != actual:
                        raise RunArtifactError("JUnit outcome 计数与原始 testcase 结果不符")
            stack.extend((child, current, depth + 1) for child in reversed(list(node)) if local(child.tag) in {"testsuite", "testsuites", "testcase"})
        elif tag == "testcase":
            if len(cases) >= MAX_CASES:
                raise RunArtifactError("JUnit 用例超过 100000，不能截断")
            selector = (node.get("classname", ""), node.get("name", ""))
            if not selector[1] or selector in selectors:
                raise RunArtifactError("JUnit testcase 名称缺失或 selector 重复；不能猜测重跑最终状态")
            selectors.add(selector)
            case_id = properties(node).get("testcase_id")
            mapped = ids.get(selector)
            if case_id and mapped and case_id != mapped:
                raise RunArtifactError("JUnit testcase_id 与显式映射冲突")
            case_id = case_id or mapped
            if not case_id or case_id in used_ids:
                raise RunArtifactError("JUnit testcase ID 缺失或重复，禁止按文件名猜测")
            used_ids.add(case_id)
            revision, configuration = inherited.get("run_revision"), inherited.get("run_configuration")
            if not revision or not configuration:
                raise RunArtifactError("JUnit 原始 suite 缺少 runner 记录的 run_revision/run_configuration")
            inputs = None
            if revision == "WORKING":
                try:
                    inputs = json.loads(inherited.get("run_input_sha256", ""))
                except ValueError as error:
                    raise RunArtifactError("WORKING JUnit 缺少原始输入哈希 JSON") from error
                if not isinstance(inputs, dict) or not inputs or any(not isinstance(k, str) or not isinstance(v, str) or not re.fullmatch(r"[0-9a-f]{64}", v) for k, v in inputs.items()):
                    raise RunArtifactError("WORKING 原始输入哈希映射不合法")
            contexts.append((revision, configuration, inputs))
            outcomes = {local(child.tag) for child in node} & {"failure", "error", "skipped"}
            if node.get("status") not in (None, "run", "notrun") or node.get("result") not in (None, "completed", "skipped", "suppressed"):
                raise RunArtifactError("JUnit 含未支持的显式 testcase 状态，不能猜测通过")
            if node.get("status") == "notrun" or node.get("result") in {"skipped", "suppressed"}:
                outcomes.add("skipped")
            if "skipped" in outcomes and outcomes & {"failure", "error"}:
                raise RunArtifactError("JUnit 用例同时 skipped 和 failed/error，状态冲突")
            state = "failed" if outcomes & {"failure", "error"} else "not_run" if "skipped" in outcomes else "passed"
            cases.append({"id": case_id, "state": state, "source_selector": {"classname": selector[0], "name": selector[1]}})
    if not cases:
        raise RunArtifactError("JUnit 没有 testcase，不能当作通过")
    if mapping is not None and set(ids) != selectors:
        raise RunArtifactError("JUnit ID 映射必须恰好覆盖全部原始 selector")
    if any(context != contexts[0] for context in contexts):
        raise RunArtifactError("JUnit 混合多个 revision/configuration/input 内容版本")
    result = {"format": "chip-review-run-result/v1", "run_revision": contexts[0][0],
              "run_configuration": contexts[0][1], "testcases": cases}
    if contexts[0][2] is not None:
        result["run_input_sha256"] = contexts[0][2]
    return result


def import_junit(report: Path, mapping: Path | None = None) -> dict:
    data = bounded_read(report)
    map_bytes = bounded_read(mapping) if mapping else None
    try:
        map_value = json.loads(map_bytes) if map_bytes is not None else None
    except (ValueError, UnicodeDecodeError) as error:
        raise RunArtifactError("JUnit ID 映射不是可读 JSON") from error
    value = parse_junit(data, map_value)
    value["adapter"] = {"format": "chip-review-junit-adapter/v1",
                        "report": {"path": str(report.resolve()), "sha256": hashlib.sha256(data).hexdigest()},
                        "mapping": {"path": str(mapping.resolve()), "sha256": hashlib.sha256(map_bytes).hexdigest()} if mapping else None,
                        "outcome_fingerprint": canonical_hash(value)}
    return value


def verify_adapter(value: dict, read_captured) -> None:
    """Re-derive normalized outcomes from captured raw inputs, not an edited JSON."""
    adapter = value.get("adapter")
    if not isinstance(adapter, dict) or adapter.get("format") != "chip-review-junit-adapter/v1" or set(adapter) != {"format", "report", "mapping", "outcome_fingerprint"}:
        raise RunArtifactError("不支持的运行制品 adapter 来源格式")
    def read(reference):
        if not isinstance(reference, dict) or not isinstance(reference.get("path"), str) or not reference["path"]:
            raise RunArtifactError("adapter 缺少原始制品路径")
        data = read_captured(reference["path"])
        if len(data) > MAX_INPUT or hashlib.sha256(data).hexdigest() != reference.get("sha256"):
            raise RunArtifactError("adapter 原始制品内容版本不符")
        return data
    data = read(adapter["report"])
    try:
        mapping = json.loads(read(adapter["mapping"])) if adapter["mapping"] is not None else None
    except (ValueError, UnicodeDecodeError) as error:
        raise RunArtifactError("adapter 原始 ID 映射不可读") from error
    expected = parse_junit(data, mapping)
    actual = {key:item for key,item in value.items() if key != "adapter"}
    if actual != expected or adapter["outcome_fingerprint"] != canonical_hash(expected):
        raise RunArtifactError("转换后的运行结论与捕获的 JUnit 原文不一致")
