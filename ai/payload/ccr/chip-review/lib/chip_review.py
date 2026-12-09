#!/usr/bin/env python3
"""Deterministic review preparation and finding validation for chip projects.

This module intentionally has no model SDK dependency.  It supplies the hard
constraints around a model: review scope, task grouping, scenario-specific
evidence requirements, stable task fingerprints, and position validation.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
from html import escape
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any


TOOL_VERSION = "0.4.37-rc.48"
# Default profile: target deployments use DeepSeek-V4-Flash with roughly a
# 500k-token context. Keep tasks coherent enough for architectural review
# while leaving room for rules, evidence, and the agent response.
FULL_SCAN_MAX_FILES = 64
FULL_SCAN_MAX_LINES = 20_000
FULL_SCAN_MAX_BYTES = 1024 * 1024
CHINESE_PROSE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
SCENARIOS: dict[str, dict[str, Any]] = {
    "rtl": {
        "title": "RTL / 静态语义审查",
        "scope": "diff",
        "patterns": ("*.sv", "*.svh", "*.v", "*.vh"),
        "rules": ("检查复位、时钟、位宽、参数化、连接和断言；只有可能改变硬件行为的结论才报告。",),
        "evidence_any": ("source", "compiler"),
    },
    "verification": {
        "title": "验证环境审查",
        "scope": "diff",
        "patterns": ("*.sv", "*.svh", "*.f", "*.py", "*.tcl", "*.yaml", "*.yml"),
        "rules": (
            "检查验证环境的生命周期、stimulus/driver、monitor/checker/reference model、reset、assertion、coverage 和测试可重复性；UVM 环境额外检查 phase、objection、sequence 与 TLM。",
            "对 Python/cocotb 或自定义验证框架，检查 coroutine/并发任务的退出、超时、异常传播、DUT 句柄/接口绑定和可机器读取的回归结果，而不是套用 UVM 专属术语。",
            "只有在源码、配置或日志能证明行为时报告；覆盖率、回归通过和动态死锁不可由源码单独推断。",
        ),
        "evidence_any": ("source", "test_or_log", "compiler"),
    },
    "verification_architecture": {
        "title": "验证环境架构与 BT/IT/ST 复用审查",
        "scope": "full",
        "patterns": ("*.sv", "*.svh", "*.f", "*.py", "*.tcl", "*.yaml", "*.yml", "*.md"),
        "rules": (
            "先根据当前源码、Feature/Testcase 和方案识别组件职责及已有复用承诺；未来 IT/ST 或版本尚未存在时，仍检查现有结构的适配成本，以明确变化触发条件的前瞻风险记录，不将未知需求报告为当前缺陷。",
            "检查 test、scenario、env、agent、adapter、fixture 的边界：可复用组件不得依赖特定 DUT 的绝对层次路径、固定实例名、固定端口数、固定时钟/复位名，除非背景材料明确该限制。",
            "检查实例数、接口绑定、protocol adapter、test parameter 和 build/run 配置是否由集中、类型一致、可追溯的配置控制；UVM 的 config_db get/set 或自定义配置加载失败必须有源码、日志或编译证据。",
            "围绕项目实际变化轴检查配置与职责边界：实例规模、层级绑定、接口协议、数据格式或测试组合等。仅检查材料或当前结构提示的变化，不要求所有项目支持全部变体，也不限定为某种资源实例模板。",
            "检查资源索引、数组/队列、连接循环、transaction 标识、coverage cross 和 report 命名是否对配置规模闭合；只有背景材料中的支持矩阵与源码共同证明某个规模需要大量手工改动、遗漏连接或错误索引时，才报告可演进性缺陷。",
            "在 UVM 中，检查声明为可替换或需要 override 的 component/object 是否用 type_id::create 建立；在其他框架中，检查已声明的 dependency injection、factory 或 fixture 替换点是否被绕过。",
            "检查 test 是否绕过 stimulus/driver/adapter 直接操纵 DUT 内部实现；检查 monitor、reference model、checker/scoreboard 是否保持 stimulus、采集、预测和比较的职责边界。",
            "检查 reset、drain 和后台线程的责任是否能在不同层级组合；不要把项目明确的局部绑定或受控共享资源报告为架构缺陷。",
        ),
        "evidence_all": ("source", "topology"),
    },
    "verification_full_scan": {
        "title": "验证环境全量静态审查",
        "scope": "full",
        "patterns": ("*.sv", "*.svh", "*.f", "*.vf", "*.py", "*.tcl", "*.yaml", "*.yml"),
        "rules": (
            "全量指已选定的块级、集成级或独立子系统验证环境，不是全芯片验证环境的合集。按该环境的仿真、构建和回归入口建立跨文件索引；先确认顶层、filelist、编译配置、宏和包含目录，再解释 testbench、测试、接口、脚本、检查器、参考模型和覆盖率的关系。",
            "该环境拥有的公共组件可纳入约定任务范围；其他验证环境、DUT RTL 和外部共享依赖默认只作必要查证上下文，不扩大文件覆盖账本，不把范围外文件作为发现主位置。",
            "UVM 环境检查 build/connect/run phase、objection、sequence-driver、TLM 与 config_db；其他框架检查 fixture/setup/teardown、并发任务、driver/monitor/scoreboard 或等价链路、配置加载和 reset 期间的清理与重启。",
            "检查随机化/输入生成失败处理、transaction/data copy/compare 语义、队列/FIFO 的生产/消费关系、coverage/assertion 与 testcase 的可追溯性，以及回归入口是否可机器执行。",
            "对关键漏报或误报，沿现有证据核对期望值从哪里来、哪一步应判失败；快速建议要能检出错误结果，也不误拒正确结果。",
            "写“必然”“永远”或“完全没有检查”前，核对决定结论的类型、分支或调用点；证据只覆盖局部，就只报告该局部。",
            "只报告可定位到源码的高置信度静态问题；动态行为、回归状态和覆盖率达成必须附带相应运行证据，否则标记 Unverified。",
        ),
        "evidence_any": ("source", "compiler"),
    },
    "project_full_scan": {
        "title": "工程跨语言全量静态审查",
        "scope": "full",
        "patterns": ("*.sv", "*.svh", "*.v", "*.vh", "*.f", "*.py", "*.c", "*.cc", "*.cpp", "*.h", "*.hpp", "*.tcl", "*.sh", "*.yaml", "*.yml", "*.json", "*.json5", "*.hjson"),
        "rules": (
            "建立 RTL、验证环境、测试/参考模型、filelist、构建/运行脚本和配置的全量索引；按语言和职责审查，不因文件位于非 tb 目录而忽略。",
            "对 SystemVerilog 检查复位、时钟、位宽、参数化、连接和断言；对 Python/C/C++ 检查输入边界、异常/错误传播、资源和并发/生命周期，以及与验证或模型接口的一致性。",
            "检查跨语言调用、生成脚本、filelist、配置和测试入口之间的契约；只有源码或编译器证据能定位的问题才报告。动态行为、性能、回归通过和覆盖率达成仍需要对应运行制品。",
        ),
        "evidence_any": ("source", "compiler"),
    },
    "verification_performance": {
        "title": "验证环境性能与容量审查",
        "scope": "full",
        "patterns": ("*.sv", "*.svh", "*.f", "*.py", "*.tcl", "*.yaml", "*.yml"),
        "rules": (
            "先从 profile、仿真统计或日志确定热点和容量目标；没有运行证据时，只可报告静态风险或标记 Unverified，不得断言实际性能退化。",
            "检查每笔 transaction 的无界队列/FIFO、全量扫描、嵌套匹配、重复 clone/copy/compare、重复格式化 sprint/convert2string、无级别保护的大量日志和无限制 transaction recording。",
            "检查在高频路径中反复创建对象、查找 config/resource、fork 后台进程或轮询；仅当调用频率、队列规模或生命周期能由 profile/日志和源码共同证明时，报告 high/critical。",
            "检查超时、backpressure、队列水位和线程退出是否有可观测指标；不要把小规模 testbench 的一次性初始化或项目明确允许的 debug/recording 报告为性能缺陷。",
        ),
        "evidence_all": ("source", "profile"),
    },
    "traceability": {
        "title": "Feature List / Testcase List 可追溯性审查",
        "scope": "diff",
        "patterns": ("*.md", "*.xlsx", "*.csv", "*.sv", "*.svh", "*.v", "*.vh", "*.f", "*.py", "*.c", "*.cc", "*.cpp", "*.h", "*.hpp", "*.tcl", "*.sh", "*.yaml", "*.yml", "*.json", "*.json5", "*.hjson", "*.xml"),
        "rules": (
            "从当前任务中的 Feature List、Testcase List、测试计划、testcase、sequence/脚本、checker/coverage 与运行制品建立可追溯链；不得仅凭文件名、注释或模糊的文本匹配宣称已覆盖。",
            "逐项使用 Implemented、Partial、Missing 或 Unverified：Implemented 必须有需求/特性、可执行 testcase 和可定位实现或运行证据；Partial 必须说明缺少的场景、检查、覆盖或证据；Unverified 表示材料不足；Missing 仅在权威清单与选定审查范围均已检查后才能使用。",
            "区分 testcase 存在、testcase 被回归入口调用、实际通过、功能点被 checker/assertion 检查和 coverage 达成；源码不能单独证明执行、通过或 coverage 达成。",
            "当 Feature/Testcase 清单不在任务范围、版本不明确或缺少执行结果时，继续输出可定位的局部关联，并把无法确认的结论标为 Unverified；只询问会改变覆盖承诺的最小问题。",
        ),
        "evidence_any": ("source", "test_or_log"),
    },
    "ticket": {
        "title": "问题单 / DTS / 缺陷修复审查",
        "scope": "diff",
        "patterns": ("*",),
        "rules": ("核对问题描述、验收条件、修复范围和回归证据；不可由源码推断回归已通过。",),
        "evidence_any": ("source", "ticket", "test_or_log"),
    },
}


class ReviewError(RuntimeError):
    pass


def run_git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repo), *args], text=True, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, check=False,
    )
    if completed.returncode:
        raise ReviewError(completed.stderr.strip() or "git command failed")
    return completed.stdout


def git_tracked_changes(repo: Path, from_ref: str, to_ref: str) -> list[tuple[str, str]]:
    endpoints = (from_ref,) if to_ref == "WORKING" else (from_ref, to_ref)
    raw = run_git(repo, "diff", "--name-status", "-z", "--find-renames", *endpoints)
    fields = raw.split("\0")
    result: list[tuple[str, str]] = []
    index = 0
    while index < len(fields) - 1:
        status = fields[index]
        index += 1
        if not status:
            continue
        if status.startswith("R") or status.startswith("C"):
            if index + 1 >= len(fields):
                raise ReviewError("malformed Git rename record")
            old_path, new_path = fields[index], fields[index + 1]
            index += 2
            result.append((status, f"{old_path} -> {new_path}"))
        else:
            result.append((status, fields[index]))
            index += 1
    return result


def related_key(path: str) -> str:
    name = Path(path.split(" -> ")[-1]).name
    stem = Path(name).stem.lower()
    for suffix in ("_pkg", "_tb", "_test", "_tests", "_uvm", "_rtl", "_impl"):
        if stem.endswith(suffix):
            stem = stem[: -len(suffix)]
    return f"{Path(path.split(' -> ')[-1]).parent.as_posix()}::{stem}"


def matches_scenario(path: str, scenario: dict[str, Any]) -> bool:
    name = path.split(" -> ")[-1]
    return any(fnmatch.fnmatch(name, pattern) or fnmatch.fnmatch(Path(name).name, pattern) for pattern in scenario["patterns"])


def matches_include(path: str, include_patterns: tuple[str, ...]) -> bool:
    """Return whether a repository-relative path is inside an optional review boundary."""
    if not include_patterns:
        return True
    name = path.split(" -> ")[-1]
    return any(fnmatch.fnmatch(name, pattern.rstrip("/")) or fnmatch.fnmatch(name, f"{pattern.rstrip('/')}/*") for pattern in include_patterns)


def git_tracked_files(repo: Path, ref: str) -> list[str]:
    if ref == "WORKING":
        from review_snapshot import working_paths
        return working_paths(repo, "git")
    else:
        raw = run_git(repo, "ls-tree", "-r", "--name-only", ref)
    return [path for path in raw.splitlines() if path]


def svn_tracked_files(repo: Path, ref: str) -> list[str]:
    if ref == "WORKING":
        from review_snapshot import working_paths
        return working_paths(repo, "svn")
    raw = run_svn(repo, "list", "-R", "-r", ref.removeprefix("r"), ".")
    return [path.removeprefix("./") for path in raw.splitlines() if path and not path.endswith("/")]


def verification_file_role(path: str) -> str:
    suffix = Path(path).suffix.lower()
    if suffix in {".sv", ".svh", ".v", ".vh", ".vhd", ".vhdl"}:
        return "hdl"
    if suffix in {".f", ".vf"}:
        return "filelist"
    if suffix in {".py", ".cpp", ".cc", ".c", ".h", ".hpp"}:
        return "test_or_model_code"
    if suffix in {".tcl", ".sh", ".mk"}:
        return "build_or_run_script"
    if suffix in {".yaml", ".yml", ".json", ".json5", ".hjson", ".xml"}:
        return "configuration"
    if suffix in {".md", ".rst", ".txt", ".csv", ".xlsx"}:
        return "documentation_or_plan"
    return "other"


def full_scan_groups(
    changes: list[tuple[str, str]], line_counts: dict[str, int], max_files: int, max_lines: int,
    byte_counts: dict[str, int] | None = None, max_bytes: int = FULL_SCAN_MAX_BYTES,
) -> list[tuple[str, list[tuple[str, str]], list[str]]]:
    """Pack related full-scan files into bounded model-review tasks.

    Full scan means full *project coverage*, not one unbounded model prompt.
    Related stems stay together whenever possible; a large cluster is split only
    at file boundaries and each task records the source clusters it represents.
    A source file is never split: an oversized file gets its own task so one
    reviewer can reason about its complete control/data flow.
    """
    if max_files < 1 or max_lines < 1 or max_bytes < 1:
        raise ReviewError("full scan limits must be positive")
    byte_counts = byte_counts or {}
    clusters: dict[str, list[tuple[str, str]]] = {}
    for item in changes:
        clusters.setdefault(related_key(item[1]), []).append(item)
    packed: list[tuple[list[tuple[str, str]], list[str]]] = []
    current: list[tuple[str, str]] = []
    current_keys: list[str] = []
    current_lines = 0
    current_bytes = 0

    def flush() -> None:
        nonlocal current, current_keys, current_lines, current_bytes
        if current:
            packed.append((current, current_keys))
        current, current_keys, current_lines = [], [], 0
        current_bytes = 0

    for key in sorted(clusters):
        cluster = sorted(clusters[key], key=lambda item: item[1])
        cluster_lines = sum(line_counts.get(path, 0) for _, path in cluster)
        cluster_bytes = sum(byte_counts.get(path, 0) for _, path in cluster)
        if current and (len(current) + len(cluster) > max_files or current_lines + cluster_lines > max_lines or current_bytes + cluster_bytes > max_bytes):
            flush()
        if len(cluster) <= max_files and cluster_lines <= max_lines and cluster_bytes <= max_bytes:
            current.extend(cluster)
            current_keys.append(key)
            current_lines += cluster_lines
            current_bytes += cluster_bytes
            continue
        # A single cluster is too large. Preserve its identity but emit bounded
        # file groups rather than silently overflowing the model context.
        flush()
        for item in cluster:
            item_lines = line_counts.get(item[1], 0)
            item_bytes = byte_counts.get(item[1], 0)
            if current and (len(current) >= max_files or current_lines + item_lines > max_lines or current_bytes + item_bytes > max_bytes):
                flush()
            current.append(item)
            current_keys.append(key) if key not in current_keys else None
            current_lines += item_lines
            current_bytes += item_bytes
        flush()
    flush()
    return [(f"full-scan::{number:03d}", entries, keys) for number, (entries, keys) in enumerate(packed, start=1)]


def full_scan_inventory(changes: list[tuple[str, str]], line_counts: dict[str, int]) -> dict[str, Any]:
    roles: dict[str, int] = {}
    roots: dict[str, int] = {}
    for _, path in changes:
        roles[verification_file_role(path)] = roles.get(verification_file_role(path), 0) + 1
        parts = Path(path).parts
        root = parts[0] if len(parts) > 1 else "."
        roots[root] = roots.get(root, 0) + 1
    return {
        "file_count": len(changes),
        "source_line_count": sum(line_counts.values()),
        "roles": dict(sorted(roles.items())),
        "top_level_directories": dict(sorted(roots.items())),
    }


def git_file_diff(repo: Path, from_ref: str, to_ref: str, path: str) -> str:
    if " -> " in path:
        path = path.split(" -> ")[-1]
    endpoints = (from_ref,) if to_ref == "WORKING" else (from_ref, to_ref)
    return run_git(repo, "diff", "--unified=12", "--find-renames", *endpoints, "--", path)


def fingerprint(value: Any) -> str:
    canonical = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def normalize_review_brief(value: Any) -> dict[str, Any]:
    """Keep the agent's commissioning decision reproducible with the task manifest."""
    if not isinstance(value, dict):
        raise ReviewError("review brief must be a JSON object")
    allowed_scope = {"变更", "验证环境全量", "工程全量", "指定范围"}
    allowed_conclusion = {"仅确认问题", "确认问题加前瞻风险"}
    allowed_interaction = {"静默执行", "仅关键缺口提问", "审查加规划"}
    scope = value.get("scope")
    conclusion = value.get("conclusion", "仅确认问题")
    interaction = value.get("interaction", "仅关键缺口提问")
    lenses = value.get("lenses", [])
    if scope not in allowed_scope:
        raise ReviewError("review brief scope 必须为变更、验证环境全量、工程全量或指定范围")
    if conclusion not in allowed_conclusion:
        raise ReviewError("review brief conclusion 不合法")
    if interaction not in allowed_interaction:
        raise ReviewError("review brief interaction 不合法")
    if not isinstance(lenses, list) or not lenses or not all(isinstance(item, str) and item for item in lenses):
        raise ReviewError("review brief lenses 必须是非空字符串数组")
    result = {
        "format": "chip-review-brief/v1",
        "scope": scope,
        "lenses": lenses,
        "conclusion": conclusion,
        "interaction": interaction,
        "direction_provided": bool(value.get("direction_provided", False)),
        "materials": value.get("materials", []),
        "assumptions": value.get("assumptions", []),
        "questions": value.get("questions", []),
    }
    for key in ("materials", "assumptions", "questions"):
        if not isinstance(result[key], list) or not all(isinstance(item, str) for item in result[key]):
            raise ReviewError(f"review brief {key} 必须是字符串数组")
    return result


def make_tasks(
    repo: Path, from_ref: str | None, to_ref: str, scenario_name: str, background: str, vcs: str = "auto",
    full_max_files: int = FULL_SCAN_MAX_FILES, full_max_lines: int = FULL_SCAN_MAX_LINES,
    include_patterns: tuple[str, ...] = (), review_brief: dict[str, Any] | None = None,
    include_unversioned: bool = False, artifacts: tuple[str, ...] = (), snapshot_parent: Path | None = None,
    trace_scope: str | None = None,
    full_max_bytes: int = FULL_SCAN_MAX_BYTES,
    require_read_proof: bool = True,
) -> dict[str, Any]:
    if scenario_name not in SCENARIOS:
        raise ReviewError(f"unsupported scenario: {scenario_name}")
    scenario = SCENARIOS[scenario_name]
    if trace_scope is not None:
        if scenario_name != "traceability" or trace_scope not in {"diff", "full"}:
            raise ReviewError("--trace-scope 只适用于 traceability，取值 diff/full")
        scenario = {**scenario, "scope": trace_scope}
    vcs = detect_vcs(repo) if vcs == "auto" else vcs
    if vcs == "git":
        changes_fn, diff_fn, source_fn, files_fn = git_tracked_changes, git_file_diff, git_source_lines, git_tracked_files
    elif vcs == "svn":
        changes_fn, diff_fn, source_fn, files_fn = svn_tracked_changes, svn_file_diff, svn_source_lines, svn_tracked_files
    else:
        raise ReviewError(f"unsupported VCS: {vcs}")
    from review_snapshot import capture, SnapshotError, path_allowed, working_paths
    try:
        snapshot = capture(repo, vcs, to_ref, include_unversioned, artifacts, snapshot_parent,
                           Path(__file__).resolve().parents[1] / "vendor/uvm-1.1d")
    except (SnapshotError, OSError) as exc:
        raise ReviewError(str(exc)) from exc
    effective_to = snapshot["revision"]
    effective_from = from_ref
    if from_ref and vcs == "git":
        effective_from = run_git(repo, "rev-parse", "--verify", f"{from_ref}^{{commit}}").strip()
    def snapshot_source(_repo: Path, _ref: str, path: str) -> list[str] | None:
        entry = snapshot["files"].get(path.split(" -> ")[-1])
        if entry is None or entry["line_count"] is None:
            return None
        return (Path(snapshot["root"]) / path.split(" -> ")[-1]).read_text(encoding="utf-8").splitlines()
    source_fn = snapshot_source
    if scenario["scope"] == "diff":
        if not from_ref:
            raise ReviewError(f"--from is required for {scenario_name}")
        changes = [(status, path) for status, path in changes_fn(repo, effective_from, effective_to) if path_allowed(path.split(" -> ")[-1]) and matches_scenario(path, scenario) and matches_include(path, include_patterns)]
        if include_unversioned and to_ref == "WORKING":
            extras = set(working_paths(repo, vcs, True)) - set(working_paths(repo, vcs, False))
            changes.extend(("U", path) for path in sorted(extras) if matches_scenario(path, scenario) and matches_include(path, include_patterns))
    else:
        changes = [("S", path) for path in snapshot["files"] if matches_scenario(path, scenario) and matches_include(path, include_patterns)]
        if not changes:
            raise ReviewError(f"no files match {scenario_name} at target {to_ref}")
    full_line_counts: dict[str, int] = {}
    input_views = {}
    from source_representation import representation, RepresentationError
    for _, path in changes:
        name = path.split(" -> ")[-1]
        if Path(name).suffix.lower() == ".xlsx" and name in snapshot["files"]:
            try:
                _, input_views[name] = representation(name, (Path(snapshot["root"]) / name).read_bytes())
            except RepresentationError as error:
                input_views[name] = {"kind": "xlsx-xml-and-cells/v1", "error": str(error), "complete_interpretation_input": False}
    if scenario["scope"] == "full":
        for _, path in changes:
            source = source_fn(repo, to_ref, path)
            if source is not None:
                full_line_counts[path] = len(source)
            elif path in input_views and "projection_lines" in input_views[path]:
                full_line_counts[path] = input_views[path]["projection_lines"]
        source_byte_counts = {path: input_views.get(path, {}).get("projection_bytes", snapshot["files"][path]["size"]) for _, path in changes}
        grouped_tasks = full_scan_groups(changes, full_line_counts, full_max_files, full_max_lines, source_byte_counts, full_max_bytes)
    else:
        groups: dict[str, list[tuple[str, str]]] = {}
        for change in changes:
            groups.setdefault(related_key(change[1]), []).append(change)
        grouped_tasks = [(key, entries, [key]) for key, entries in sorted(groups.items())]

    tasks = []
    for number, group in enumerate(grouped_tasks, start=1):
        key, entries, related_groups = group
        files = [path for _, path in entries]
        diffs = {path: diff_fn(repo, effective_from, effective_to, path) for path in files} if scenario["scope"] == "diff" else {}
        target_line_counts = {
            path.split(" -> ")[-1]: full_line_counts[path]
            for path in files if path in full_line_counts
        }
        if scenario["scope"] == "diff":
            for path in files:
                source = source_fn(repo, to_ref, path)
                if source is not None:
                    target_line_counts[path.split(" -> ")[-1]] = len(source)
                elif path.split(" -> ")[-1] in input_views and "projection_lines" in input_views[path.split(" -> ")[-1]]:
                    target_line_counts[path.split(" -> ")[-1]] = input_views[path.split(" -> ")[-1]]["projection_lines"]
        task = {
            "id": f"task-{number:03d}",
            "group": key,
            "related_groups": related_groups,
            "changes": [{"status": status, "path": path} for status, path in entries],
            "files": files,
            "diffs": diffs,
            "target_line_counts": target_line_counts,
            "rules": list(scenario["rules"]),
            "scan_scope": scenario["scope"],
            "required_evidence_any": list(scenario.get("evidence_any", ())),
            "required_evidence_all": list(scenario.get("evidence_all", ())),
            "estimated_source_lines": sum(target_line_counts.values()),
            "estimated_source_bytes": sum(input_views.get(path.split(" -> ")[-1], {}).get("projection_bytes", snapshot["files"].get(path.split(" -> ")[-1], {}).get("size", 0)) for path in files),
            "snapshot_id": snapshot["snapshot_id"],
            "target_sha256": {path.split(" -> ")[-1]: snapshot["files"][path.split(" -> ")[-1]]["sha256"] for path in files if path.split(" -> ")[-1] in snapshot["files"]},
        }
        if any(path.split(" -> ")[-1] in input_views for path in files):
            task["input_representations"] = {path.split(" -> ")[-1]: input_views[path.split(" -> ")[-1]]
                                              for path in files if path.split(" -> ")[-1] in input_views}
        oversized_files = [path.split(" -> ")[-1] for path in files if target_line_counts.get(path.split(" -> ")[-1], 0) > full_max_lines or input_views.get(path.split(" -> ")[-1], {}).get("projection_bytes", snapshot["files"].get(path.split(" -> ")[-1], {}).get("size", 0)) > full_max_bytes]
        if oversized_files:
            task["context_exception"] = {
                "reason": "one or more files exceed a source line/byte budget and remain whole",
                "files": oversized_files,
                "source_line_budget": full_max_lines,
                "source_byte_budget": full_max_bytes,
            }
        task["fingerprint"] = fingerprint(task)
        tasks.append(task)

    manifest = {
        "format": "chip-review-tasks/v2",
        "tool_version": TOOL_VERSION,
        "repository": str(repo.resolve()),
        "vcs": vcs,
        "from": from_ref,
        "to": to_ref,
        "scenario": scenario_name,
        "scenario_title": scenario["title"],
        "background": background,
        "background_status": "provided" if background.strip() else "missing",
        "include_patterns": list(include_patterns),
        "tasks": tasks,
        "snapshot": snapshot,
        "resolved_target": effective_to,
        "input_policy": {"include_unversioned": include_unversioned, "source": "versioned files plus scheduled additions by default; caches/runtime/review outputs excluded"},
        "completion_policy": {"require_read_proof": require_read_proof, "interpretation": "whole-file delivery consistency is separate from model comprehension and semantic correctness"},
    }
    if review_brief is not None:
        manifest["review_brief"] = normalize_review_brief(review_brief)
    if scenario["scope"] == "full":
        manifest["project_inventory"] = full_scan_inventory(changes, full_line_counts)
        manifest["project_inventory"]["source_byte_count"] = sum(source_byte_counts.values())
        manifest["full_scan_limits"] = {"max_files_per_task": full_max_files, "max_source_lines_per_task": full_max_lines, "max_source_bytes_per_task": full_max_bytes}
    manifest["fingerprint"] = fingerprint(manifest)
    if to_ref == "WORKING":
        # Do not mix a frozen source with a diff captured after concurrent edits.
        current = set(working_paths(repo, vcs, include_unversioned))
        def working_matches(path):
            source, entry = repo / path, snapshot["files"][path]
            try:
                if source.is_symlink() != ("source_link" in entry):
                    return False
                if source.is_symlink() and os.readlink(source) != entry["source_link"]["target"]:
                    return False
                if any(parent.is_symlink() for parent in source.parents if parent != repo and parent.is_relative_to(repo)):
                    return False
                return hashlib.sha256(source.read_bytes()).hexdigest() == entry["sha256"]
            except OSError:
                return False
        if current != set(snapshot["files"]) or not all(working_matches(path) for path in current):
            raise ReviewError("WORKING 在 prepare 期间发生变化，请重新准备审查")
    return manifest


def git_source_lines(repo: Path, ref: str, path: str) -> list[str] | None:
    if " -> " in path:
        path = path.split(" -> ")[-1]
    if ref == "WORKING":
        try:
            return (repo / path).read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            return None
    try:
        return run_git(repo, "show", f"{ref}:{path}").splitlines()
    except ReviewError:
        return None


def run_svn(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["svn", *args], cwd=repo, text=True, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, check=False,
    )
    if completed.returncode:
        raise ReviewError(completed.stderr.strip() or "svn command failed")
    return completed.stdout


def svn_range_args(from_ref: str, to_ref: str) -> list[str]:
    if from_ref == "BASE" and to_ref == "WORKING":
        return []
    if to_ref == "WORKING":
        return ["-r", from_ref.removeprefix("r")]
    return ["-r", f"{from_ref.removeprefix('r')}:{to_ref.removeprefix('r')}"]


def svn_tracked_changes(repo: Path, from_ref: str, to_ref: str) -> list[tuple[str, str]]:
    try:
        raw = run_svn(repo, "diff", "--summarize", "--xml", *svn_range_args(from_ref, to_ref), ".")
    except ReviewError as error:
        if (from_ref, to_ref) != ("BASE", "WORKING") or not re.search(r"\bE200007:", str(error)):
            raise
        return svn_working_status_changes(repo)
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise ReviewError(f"cannot parse svn diff summary: {exc}") from exc
    status_map = {"modified": "M", "added": "A", "deleted": "D", "replaced": "R"}
    result: list[tuple[str, str]] = []
    for node in root.findall(".//path"):
        if node.get("kind") != "file" or node.get("item") not in status_map:
            continue
        path = (node.text or "").removeprefix("./")
        if path:
            result.append((status_map[node.get("item", "")], path))
    return result


def svn_working_status_changes(repo: Path) -> list[tuple[str, str]]:
    """Legacy SVN only: enumerate changes against each WC item's own BASE."""
    from review_snapshot import path_allowed
    root = ET.fromstring(run_svn(repo, "status", "--xml", "--ignore-externals", "."))
    status_map = {"modified": "M", "added": "A", "deleted": "D", "replaced": "R"}
    changes = []
    for node in root.findall(".//entry"):
        status = node.find("wc-status")
        path = node.get("path", "").removeprefix("./")
        if status is None or path == "." or not path_allowed(path):
            continue
        code = status_map.get(status.get("item", ""))
        if code is None and status.get("item") == "normal" and status.get("props") == "modified":
            code = "M"
        if code is None:
            continue
        if code == "D":
            # A deleted path has no filesystem type to inspect; use WC metadata.
            info = ET.fromstring(run_svn(repo, "info", "--xml", "--", path + "@")).find("entry")
            is_file = info is not None and info.get("kind") == "file"
        else:
            is_file = (repo / path).is_file() or (repo / path).is_symlink()
        if is_file:
            changes.append((code, path))
    return changes


def svn_file_diff(repo: Path, from_ref: str, to_ref: str, path: str) -> str:
    target = (*svn_range_args(from_ref, to_ref), "--", path)
    try:
        return run_svn(repo, "diff", "--internal-diff", "-x", "-U12", *target)
    except ReviewError as error:
        # Only the legacy internal diff's unsupported -U enables this path.
        if not re.search(r"\bE200016:[^\n]*:\s*U\s*$", str(error)):
            raise
    system_diff = svn_system_diff()
    if system_diff:
        # SVN still selects the revisions, prepares the inputs and handles
        # properties/binary files. Only the text diff engine changes.
        return run_svn(repo, "diff", "--diff-cmd", system_diff, "-x", "-U12", *target)
    return run_svn(repo, "diff", "--internal-diff", *target)


def svn_system_diff() -> str | None:
    # Do not run a project-supplied executable from PATH or svn config.
    return next((name for name in ("/usr/bin/diff", "/bin/diff") if os.path.isfile(name) and os.access(name, os.X_OK)), None)


def svn_source_lines(repo: Path, ref: str, path: str) -> list[str] | None:
    if ref == "WORKING":
        try:
            return (repo / path).read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            return None
    try:
        return run_svn(repo, "cat", "-r", ref.removeprefix("r"), path).splitlines()
    except ReviewError:
        return None


def detect_vcs(repo: Path) -> str:
    if (repo / ".svn").exists():
        return "svn"
    if (repo / ".git").exists():
        return "git"
    raise ReviewError(f"cannot detect Git or SVN working copy: {repo}")


def mcp_request(server: str | list[str], cwd: Path, tool: str, arguments: dict[str, Any], startup_timeout: float = 30,
                request_timeout: float = 120, total_timeout: float = 180) -> dict[str, Any]:
    """Call a tool with bounded initialization, request, lifetime and stderr."""
    from mcp_transport import MCPConnection, TransportError
    try:
        with MCPConnection(server, cwd, TOOL_VERSION, startup_timeout, request_timeout, total_timeout) as session:
            return session.call(tool, arguments)
    except (TransportError, OSError) as exc:
        raise ReviewError(str(exc)) from exc


def mcp_evidence(repo: Path, tool: str, arguments: dict[str, Any], startup_timeout: float = 30,
                 request_timeout: float = 120, total_timeout: float = 180, manifest: dict[str, Any] | None = None,
                 filelist_root_env: list[str] | None = None, filelist_prefix_env: list[str] | None = None) -> dict[str, Any]:
    if (filelist_root_env or filelist_prefix_env) and manifest is None:
        raise ReviewError('filelist 配置必须绑定 --tasks 的不可变快照')
    if "top_modules" in arguments:
        names = arguments["top_modules"]
        if not isinstance(names, list) or not names or any(not isinstance(name, str) or not name.strip() for name in names):
            raise ReviewError("顶层模块名不能为空；重复 --top 传入多个模块名")
        arguments = {**arguments, "top_modules": list(dict.fromkeys(name.strip() for name in names))}
    from skill_runtime import bundled, ensure_runtime, SkillRuntimeError
    root = Path(__file__).resolve().parent.parent
    from_skill = bundled(root)
    server = (str(root / "bin/pyslang-mcp-isolated") if from_skill else
              os.environ.get("CHIP_REVIEW_MCP_SERVER") or shutil.which("pyslang-mcp-isolated"))
    if not server or not Path(server).is_file() or not os.access(server, os.X_OK):
        raise ReviewError("missing executable pyslang-mcp-isolated; run setup-isolated-pyslang-mcp first")
    preflight = None
    inputs = None

    def command() -> str | list[str]:
        if not from_skill:
            return server
        # Initialize before the stdio startup/request timers start.
        try:
            ensure_runtime(root)
        except (SkillRuntimeError, OSError) as exc:
            raise ReviewError(str(exc)) from exc
        return [sys.executable, "-I", "-B", server]

    if manifest is None:
        raw_result = mcp_request(command(), repo, tool, arguments, startup_timeout, request_timeout, total_timeout)
    else:
        from review_snapshot import verify, compiler_closure, SnapshotError
        from mcp_transport import MCPConnection, TransportError
        completion_ledger(manifest, [])
        snapshot = manifest.get("snapshot")
        if not isinstance(snapshot, dict) or snapshot.get("repository") != str(repo.resolve()) or manifest.get("repository") != str(repo.resolve()):
            raise ReviewError("MCP 必须绑定本项目 prepare 生成的快照")
        try:
            verify(snapshot)
            arguments = dict(arguments)
            arguments["project_root"] = snapshot["root"]
            for key in ("files", "filelist"):
                names = arguments.get(key)
                if names is None:
                    continue
                names = [names] if key == "filelist" else names
                normalized = []
                for name in names:
                    path = Path(name)
                    if path.is_absolute():
                        path = path.resolve()
                    if path.is_absolute() and path.is_relative_to(repo.resolve()):
                        name = path.relative_to(repo.resolve()).as_posix()
                    elif path.is_absolute():
                        raise ReviewError(f"MCP 输入不属于项目：{name}")
                    if name not in snapshot["files"]:
                        raise ReviewError(f"MCP 输入未被纳入快照：{name}")
                    normalized.append(name)
                arguments[key] = normalized[0] if key == "filelist" else normalized
            env = os.environ.copy()
            from filelist_config import project_environment, ConfigurationError
            try:
                configured=project_environment(snapshot['root'],filelist_root_env or [],filelist_prefix_env or [])
            except ConfigurationError as error:
                raise ReviewError(str(error)) from error
            env.update(configured)
            env['PYSLANG_MCP_FILELIST_ROOT_VARS']=','.join(n for n in configured if n.endswith('_ROOT'))
            env['PYSLANG_MCP_FILELIST_PREFIX_VARS']=','.join(n for n in configured if n.endswith('_PREFIX'))
            if snapshot.get("uvm_root"):
                env["PYSLANG_MCP_UVM_ROOT"] = snapshot["uvm_root"]
            with MCPConnection(command(), Path(snapshot["root"]), TOOL_VERSION, startup_timeout, request_timeout, total_timeout, env) as session:
                raw_summary = session.call("pyslang_get_project_summary", {**arguments, "max_diagnostics": 0, "max_design_units": 0, "max_children": 0})
                preflight = mcp_payload(raw_summary, "pyslang_get_project_summary")
                if "top_modules" in arguments and preflight.get("project", {}).get("top_modules") != arguments["top_modules"]:
                    raise ReviewError("MCP 未确认使用指定的顶层模块")
                inputs = compiler_closure(snapshot, preflight)
                raw_result = session.call(tool, arguments)
            verify(snapshot)
        except (SnapshotError, TransportError, OSError) as exc:
            raise ReviewError(str(exc)) from exc
    result = mcp_payload(raw_result, tool)
    value = {
        "format": "chip-review-mcp-evidence/v2" if manifest is not None else "chip-review-mcp-evidence/v1",
        "tool": tool,
        "server": str(Path(server).resolve()),
        "server_sha256": hashlib.sha256(Path(server).read_bytes()).hexdigest(),
        "project_root": str(repo.resolve()),
        "arguments": arguments,
        "result": result,
        "execution": raw_result.get("_ccr_transport", {}),
    }
    if manifest is not None:
        value.update(manifest_fingerprint=manifest["fingerprint"], snapshot_id=manifest["snapshot"]["snapshot_id"], compiler_inputs=inputs, preflight_summary=preflight)
        value['filelist_environment']={'roots':filelist_root_env or [],'prefixes':filelist_prefix_env or []}
    value["evidence_id"] = fingerprint(value)
    return value


def mcp_payload(raw_result: dict[str, Any], tool: str) -> dict[str, Any]:
    texts = [item.get("text", "") for item in raw_result.get("content", []) if isinstance(item, dict) and item.get("type") == "text"]
    try:
        result = json.loads("\n".join(texts))
    except json.JSONDecodeError as exc:
        raise ReviewError(f"MCP {tool} returned non-JSON text: {exc}") from exc
    if not isinstance(result, dict) or not result:
        raise ReviewError(f"MCP {tool} returned an empty or non-object payload")
    return result


def compiler_evidence_errors(manifest: dict[str, Any], finding: dict[str, Any], item: dict[str, Any], document: dict[str, Any]) -> list[str]:
    if document.get("format") == "chip-review-slang-definition/v1":
        from slang_evidence import validate
        try:
            validate(manifest, finding, item, document)
            return []
        except (OSError, ValueError, KeyError, TypeError, IndexError) as error:
            return [f"SlangServer evidence: {error}"]
    from review_snapshot import compiler_closure, SnapshotError
    errors = []
    expected_id = fingerprint({k: v for k, v in document.items() if k != "evidence_id"})
    if document.get("evidence_id") != expected_id or item.get("evidence_id") != expected_id:
        errors.append("compiler evidence 内容哈希不匹配")
    if document.get("format") != "chip-review-mcp-evidence/v2" or document.get("manifest_fingerprint") != manifest["fingerprint"] or document.get("snapshot_id") != manifest.get("snapshot", {}).get("snapshot_id"):
        errors.append("compiler evidence 未绑定本次 manifest/快照")
    snapshot = manifest.get("snapshot")
    if not isinstance(snapshot, dict):
        return errors + ["审查任务没有可信快照，请重新 prepare"]
    arguments = document.get("arguments")
    execution = document.get("execution")
    if document.get("project_root") != manifest["repository"] or not isinstance(arguments, dict) or arguments.get("project_root") != snapshot["root"]:
        errors.append("compiler evidence 的 project_root 与目标快照不一致")
    if not isinstance(execution, dict) or execution.get("status") != "success" or not isinstance(document.get("tool"), str) or document.get("tool") not in {"pyslang_get_diagnostics", "pyslang_get_project_summary"}:
        errors.append("compiler evidence 没有受支持工具的成功执行记录")
    result = document.get("result")
    if not isinstance(result, dict) or not result:
        errors.append("compiler evidence 没有实际工具结果")
    elif result.get("project_root", snapshot["root"]) != snapshot["root"] or (isinstance(result.get("project"), dict) and result["project"].get("project_root") != snapshot["root"]):
        errors.append("compiler evidence 实际结果来自其他 project_root")
    try:
        closure = compiler_closure(snapshot, document.get("preflight_summary", {}))
        if closure != document.get("compiler_inputs") or finding.get("path") not in closure:
            errors.append("compiler evidence 编译输入与快照/发现文件不一致")
    except (SnapshotError, TypeError, ValueError) as exc:
        errors.append(str(exc))
    pointer = item.get("result_pointer")
    value = document.get("result")
    try:
        if not isinstance(pointer, str) or not pointer.startswith("/"):
            raise ValueError("compiler evidence 必须提供具体 result_pointer")
        for token in pointer[1:].split("/"):
            token = token.replace("~1", "/").replace("~0", "~")
            value = value[int(token)] if isinstance(value, list) else value[token]
        if value is None or value == {} or value == [] or value == "":
            raise ValueError("compiler evidence 指向空结果")
        if isinstance(value, dict) and isinstance(value.get("location"), dict) and value["location"].get("file"):
            location = value["location"]
            source = Path(location["file"])
            name = source.relative_to(snapshot["root"]).as_posix() if source.is_absolute() and source.is_relative_to(snapshot["root"]) else source.as_posix()
            if name != finding.get("path"):
                raise ValueError("compiler evidence 引用的位置不属于该发现文件")
    except (KeyError, TypeError, IndexError, ValueError) as exc:
        errors.append(f"compiler evidence result_pointer 无效：{exc}")
    return errors


def chinese_prose_error(value: Any) -> bool:
    """Keep review prose Chinese-first while permitting English terms and code.

    A finding still needs Chinese explanatory text, but protocol names, API names,
    signal/class identifiers, file excerpts, and short English terminology are all
    legitimate parts of a hardware review and must not be rejected.
    """
    return not isinstance(value, str) or not value.strip() or not CHINESE_PROSE.search(value)


def completion_ledger(manifest: dict[str, Any], results: list[Any], read_proofs=None, require_read_proof=False) -> dict[str, Any]:
    """Recompute completion from task envelopes; never trust a supplied summary."""
    if not isinstance(manifest, dict) or manifest.get("format") in {"chip-review-task-index/v1", "chip-review-task-dispatch/v1"}:
        raise ReviewError("请使用原始 manifest；dispatch 任务投影不能替代 --tasks")
    if not isinstance(results, list):
        raise ReviewError("task_results 必须是数组")
    unsigned = {key: value for key, value in manifest.items() if key != "fingerprint"}
    if manifest.get("fingerprint") != fingerprint(unsigned):
        raise ReviewError("manifest fingerprint 校验失败，请重新 prepare")
    tasks = manifest["tasks"]
    task_map = {task["id"]: task for task in tasks}
    if len(task_map) != len(tasks):
        raise ReviewError("manifest 包含重复 task ID")
    for task in tasks:
        if task.get("fingerprint") != fingerprint({k: v for k, v in task.items() if k != "fingerprint"}):
            raise ReviewError(f"任务 {task['id']} fingerprint 校验失败")
    grouped: dict[str, list[dict[str, Any]]] = {}
    invalid_results = []
    for index, result in enumerate(results):
        if not isinstance(result, dict) or not isinstance(result.get("task_id"), str) or result.get("task_id") not in task_map:
            invalid_results.append({"index": index + 1, "reason": "结果未绑定已知任务"})
            continue
        grouped.setdefault(result["task_id"], []).append(result)
    rows = []
    for task in tasks:
        entries = grouped.get(task["id"], [])
        row = {"task_id": task["id"], "task_fingerprint": task["fingerprint"], "status": "missing", "reviewer": None, "reason": "未收到任务完成记录"}
        if len(entries) > 1:
            row.update(status="invalid", reason="同一任务重复返回；须明确选择一个最终结果")
        elif entries:
            result = entries[0]
            errors = []
            if result.get("format") not in {"chip-review-task-result/v1", "chip-review-task-result/v2"}:
                errors.append("任务结果格式不合法")
            if result.get("manifest_fingerprint") != manifest["fingerprint"] or result.get("task_fingerprint") != task["fingerprint"]:
                errors.append("结果指纹与本次任务不匹配")
            reviewer = result.get("reviewer")
            if not isinstance(reviewer, str) or not reviewer.strip():
                errors.append("缺少 reviewer/agent 标识")
            status = result.get("status")
            coverage = result.get("file_coverage")
            if result.get("format") == "chip-review-task-result/v2" and coverage is None:
                errors.append("v2 结果必须提供 file_coverage，不能省略全文件覆盖声明")
            if coverage is not None:
                expected_paths = {p.split(" -> ")[-1] for p in task["files"]}
                if not isinstance(coverage, dict) or set(coverage) != expected_paths:
                    errors.append("file_coverage 必须恰好覆盖原始 task 全部分配文件")
                else:
                    for path, entry in coverage.items():
                        if not isinstance(entry, dict) or entry.get("status") not in {"complete", "incomplete"}:
                            errors.append("file_coverage 条目须声明 complete/incomplete")
                            continue
                        expected_hash = task.get("target_sha256", {}).get(path)
                        if not isinstance(expected_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_hash) or entry.get("source_sha256") != expected_hash:
                            errors.append("file_coverage 源码哈希与原始任务不符")
                        if entry["status"] == "incomplete" and status == "completed":
                            errors.append("存在未完整审查文件，不得声明 completed")
                        if entry["status"] == "incomplete" and not str(entry.get("reason", "")).strip():
                            errors.append("未完整审查文件必须说明原因")
            row["file_coverage_statement"] = "reported" if coverage is not None else "unreported"
            if not isinstance(status, str) or status not in {"completed", "failed", "skipped"}:
                errors.append("status 必须为 completed/failed/skipped")
            for category in ("forward_risks", "assumptions", "questions", "traceability_observations"):
                observations = result.get(category, [])
                if not isinstance(observations, list) or not all(isinstance(item, dict) for item in observations):
                    errors.append(f"{category} 必须是对象数组")
                elif observations and status != "completed":
                    errors.append("未完成任务不得提交前瞻观察")
                elif any(item.get("task_id", task["id"]) != task["id"] for item in observations):
                    errors.append("前瞻观察绑定其他任务")
            findings = result.get("findings")
            if not isinstance(findings, list) or not all(isinstance(item, dict) for item in findings):
                errors.append("findings 必须是对象数组；零发现也需显式空数组")
            else:
                allowed = {p.split(" -> ")[-1] for p in task["files"]}
                if any(item.get("path") not in allowed for item in findings):
                    errors.append("发现越过当前子任务范围")
                if any(item.get("task_id", task["id"]) != task["id"] for item in findings):
                    errors.append("发现绑定其他任务")
                if status != "completed" and findings:
                    errors.append("未完成任务不得提交确认发现")
            if status != "completed" and (not isinstance(result.get("reason"), str) or not result["reason"].strip()):
                errors.append("失败或跳过必须说明原因")
            row.update(status="invalid" if errors else status, reviewer=reviewer,
                       reason="；".join(errors) if errors else result.get("reason", ""),
                       result_file=result.get("result_file"), result_fingerprint=fingerprint(result))
        rows.append(row)
    counts = {status: sum(row["status"] == status for row in rows) for status in ("completed", "missing", "failed", "skipped", "invalid")}
    complete = bool(rows) and counts["completed"] == len(rows) and not invalid_results
    overall = "complete" if complete else ("no_tasks" if not rows else "partial" if counts["completed"] else "incomplete")
    value = {"format": "chip-review-completion/v1", "status": overall, "counts": counts,
            "tasks": rows, "invalid_results": invalid_results,
            "remaining_task_ids": [row["task_id"] for row in rows if row["status"] != "completed"]}
    from read_proof import enforce, ReadProofError
    try:
        return enforce(manifest, value, read_proofs or [], require_read_proof)
    except (ReadProofError, OSError, KeyError, TypeError) as exc:
        raise ReviewError(str(exc)) from exc


def validate_findings(manifest: dict[str, Any], findings: list[dict[str, Any]], evidence_documents: dict[str, dict[str, Any]] | None = None, task_results: list[Any] | None = None, authority: dict | None = None, read_proofs=None, require_read_proof=False, native_gate=None) -> dict[str, Any]:
    evidence_documents = evidence_documents or {}
    ledger = completion_ledger(manifest, task_results or [], read_proofs, require_read_proof)
    if native_gate is not None:
        from native_report_gate import enforce
        ledger=enforce(ledger,native_gate)
    snapshot_error = None
    if manifest.get("snapshot"):
        from review_snapshot import verify, SnapshotError
        try:
            verify(manifest["snapshot"])
            snapshot = manifest["snapshot"]
            if snapshot["repository"] != manifest["repository"] or snapshot["vcs"] != manifest["vcs"] or snapshot["revision"] != manifest["resolved_target"]:
                raise SnapshotError("快照与任务的项目/版本绑定不一致")
        except (SnapshotError, OSError) as exc:
            snapshot_error = str(exc)
            ledger["status"] = "invalid"
            ledger["input_integrity_error"] = snapshot_error
    completed_ids = {row["task_id"] for row in ledger["tasks"] if row["status"] == "completed"}
    allowed_files = {p.split(" -> ")[-1] for task in manifest["tasks"] for p in task["files"]}
    target_line_counts = {
        path: count for task in manifest["tasks"] for path, count in task.get("target_line_counts", {}).items()
    }
    if manifest.get("snapshot"):
        target_line_counts = {path: entry.get("line_count") or 0 for path, entry in manifest["snapshot"]["files"].items() if path in allowed_files}
    scenario = SCENARIOS[manifest["scenario"]]
    evidence_any = set(scenario.get("evidence_any", ()))
    evidence_all = set(scenario.get("evidence_all", ()))
    accepted: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    for index, finding in enumerate(findings, start=1):
        errors: list[str] = []
        if snapshot_error:
            errors.append(snapshot_error)
        if (task_results is not None or require_read_proof or manifest.get('completion_policy', {}).get('require_read_proof')) and finding.get("task_id") not in completed_ids:
            errors.append("发现所属任务没有有效完成记录")
        path = finding.get("path")
        line = finding.get("line")
        severity = finding.get("severity")
        if not isinstance(path, str) or path not in allowed_files:
            errors.append("path 不在确定的审查范围内")
        if type(line) is not int or line < 1:
            errors.append("line 必须是正整数")
        elif isinstance(path, str) and path in allowed_files:
            if line > target_line_counts.get(path, 0):
                errors.append("line 不存在于目标版本")
        if not isinstance(severity, str) or severity not in {"critical", "high", "medium", "low"}:
            errors.append("severity 必须为 critical/high/medium/low")
        evidence = finding.get("evidence", [])
        kinds = {item.get("kind") for item in evidence if isinstance(item, dict) and isinstance(item.get("kind"), str)} if isinstance(evidence, list) else set()
        if not isinstance(evidence, list) or not evidence:
            errors.append("发现必须提供可定位的实际证据")
        if isinstance(severity, str) and severity in {"critical", "high"}:
            if evidence_any and not evidence_any.intersection(kinds):
                errors.append("高严重度结论缺少该场景要求的任一证据类型")
            missing_required = evidence_all - kinds
            if missing_required:
                errors.append(f"高严重度结论缺少该场景要求的证据类型: {', '.join(sorted(missing_required))}")
        if not isinstance(finding.get("description"), str) or not finding["description"].strip():
            errors.append("description 不能为空")
        elif chinese_prose_error(finding["description"]):
            errors.append("description 应包含中文说明；英文术语和代码原文可保留")
        if chinese_prose_error(finding.get("title")):
            errors.append("title 必须提供简短中文总结；英文术语和代码原文可保留")
        for item in evidence if isinstance(evidence, list) else []:
            if not isinstance(item, dict):
                errors.append("evidence 条目必须是对象")
                continue
            kind = item.get("kind")
            if not isinstance(kind, str) or kind not in {"source", "compiler", "profile", "topology", "ticket", "test_or_log"}:
                errors.append("evidence 条目缺少受支持的 kind")
                continue
            if kind != "compiler" and not isinstance(item.get("path"), str):
                errors.append(f"{kind} evidence 缺少具体 path")
            detail = item.get("detail")
            if detail is not None and (
                chinese_prose_error(detail)
            ):
                errors.append("evidence detail 应包含中文说明；英文术语和代码原文可保留")
            if kind != "compiler":
                if manifest.get("snapshot"):
                    from review_snapshot import artifact_error
                    error = artifact_error(manifest["snapshot"], item)
                    if error:
                        errors.append(error)
                else:
                    errors.append("证据未绑定审查快照，请重新 prepare")
                continue
            evidence_id = item.get("evidence_id")
            document = evidence_documents.get(evidence_id) if isinstance(evidence_id, str) else None
            if not document:
                errors.append("compiler evidence 未由 chip-review evidence 提供或未传入 --evidence")
            else:
                errors.extend(compiler_evidence_errors(manifest, finding, item, document))
        quick = finding.get("quick_solution")
        if quick is not None:
            if not isinstance(quick, dict):
                errors.append("quick_solution 必须是对象")
            else:
                if quick.get("priority") not in {"立即处理", "需要决策", "等待验证"}:
                    errors.append("quick_solution priority 必须为立即处理、需要决策或等待验证")
                for key in ("summary", "benefit", "validation"):
                    if chinese_prose_error(quick.get(key)):
                        errors.append(f"quick_solution {key} 应包含中文说明；英文术语和代码原文可保留")
                steps = quick.get("steps")
                if not isinstance(steps, list) or not steps or any(chinese_prose_error(step) for step in steps):
                    errors.append("quick_solution steps 必须是非空、包含中文说明的步骤数组")
                if "assumption" in quick and chinese_prose_error(quick["assumption"]):
                    errors.append("quick_solution assumption 应包含中文说明；英文术语和代码原文可保留")
        entry = {"index": index, "finding": finding}
        if errors:
            entry["reasons"] = errors
            rejected.append(entry)
        else:
            accepted.append(entry)
    from forward_review import validate_forward
    prospective = validate_forward(manifest, task_results or [], ledger, chinese_prose_error, snapshot_error)
    matrix = {}
    if authority is not None:
        from traceability import validate_matrix, TraceError
        def matrix_compiler_check(proof):
            evidence_id = proof.get("evidence_id")
            document = evidence_documents.get(evidence_id) if isinstance(evidence_id, str) else None
            if not document:
                return ["compiler 关联证据未由 chip-review evidence 提供或未传入 --evidence"]
            return compiler_evidence_errors(manifest, {"path": proof.get("path"), "line": proof.get("line")}, proof, document)
        try:
            matrix["traceability"] = validate_matrix(manifest, authority, task_results or [], ledger, chinese_prose_error, matrix_compiler_check)
        except TraceError as exc:
            raise ReviewError(str(exc)) from exc
    elif any(isinstance(result, dict) and result.get("traceability_observations") for result in task_results or []):
        raise ReviewError("追溯观察必须传入 --authority 权威库存，不可静默丢弃")
    return {
        "format": "chip-review-validation/v1",
        "manifest_fingerprint": manifest["fingerprint"],
        "completion": ledger,
        "report_context": {
            "repository": manifest.get("repository", "-"),
            "vcs": manifest.get("vcs", "-"),
            "from": manifest.get("from"),
            "to": manifest.get("to", "-"),
            "scenario": manifest.get("scenario", "-"),
            "scenario_title": manifest.get("scenario_title", "-"),
            "scan_scope": next(iter({task.get("scan_scope", "-") for task in manifest.get("tasks", [])}), "-"),
            "task_count": len(manifest.get("tasks", [])),
            "file_count": len(allowed_files),
            "include_patterns": manifest.get("include_patterns", []),
            "background_status": manifest.get("background_status", "missing"),
            "snapshot_id": manifest.get("snapshot", {}).get("snapshot_id", "未绑定"),
            "snapshot_root": manifest.get("snapshot", {}).get("root", "未绑定"),
            "resolved_target": manifest.get("resolved_target", "未固定"),
        },
        "accepted": accepted,
        "rejected": rejected,
        "review_brief": manifest.get("review_brief"),
        **prospective,
        **matrix,
        **({'native_completion_gate':native_gate} if native_gate is not None else {}),
    }


def collect_findings(paths: list[Path], manifest: dict[str, Any] | None = None, read_proofs=None, require_read_proof=False) -> dict[str, Any]:
    """Merge child-reviewer outputs into one input for the validator.

    Inputs may be a bare findings array or a ``{"findings": [...]}`` object.
    This command deliberately preserves candidate findings unchanged: validation
    remains the only authority for scope, position, and evidence thresholds.
    """
    findings: list[dict[str, Any]] = []
    task_results = []
    for path in paths:
        raw = load_json(path)
        if manifest is None and isinstance(raw, dict) and any(raw.get(key) for key in ("forward_risks", "assumptions", "questions", "traceability_observations")):
            raise ReviewError("前瞻观察须使用任务信封和 collect --tasks；不能丢弃任务绑定")
        values = raw.get("findings") if isinstance(raw, dict) else raw
        if not isinstance(values, list):
            raise ReviewError(f"findings JSON {path} must be an array or {{\"findings\": [...]}}")
        if not all(isinstance(item, dict) for item in values):
            raise ReviewError(f"findings JSON {path} contains a non-object entry")
        if manifest is not None:
            result = dict(raw) if isinstance(raw, dict) else {"findings": values}
            result["result_file"] = str(path.resolve())
            task_results.append(result)
            findings.extend({**item, "task_id": result.get("task_id")} for item in values)
        else:
            findings.extend(values)
    value = {"format": "chip-review-findings/v1", "findings": findings}
    if manifest is not None:
        value.update(task_results=task_results, completion=completion_ledger(manifest, task_results, read_proofs, require_read_proof))
    return value


def markdown_report(validation: dict[str, Any]) -> str:
    if validation.get("decisions"):
        from forward_review import decision_template
        expected = decision_template(validation, fingerprint)
        if any(validation["decisions"].get(key) != expected[key] for key in ("manifest_fingerprint", "validation_fingerprint")):
            raise ReviewError("答复绑定的审查结果已改变；请重新记录 decisions")
    labels = {"critical": "严重", "high": "高", "medium": "中", "low": "低"}
    lines = ["# 芯片审查报告", "", f"- 任务指纹：`{validation['manifest_fingerprint']}`", f"- 已接受：{len(validation['accepted'])}", f"- 已拒绝：{len(validation['rejected'])}", ""]
    ledger = validation.get("completion", {})
    lines.extend(["## 审查完成度", "", f"状态：{ledger.get('status', 'unverified')}；零发现不代表全部任务已审查。", ""])
    for row in ledger.get("tasks", []):
        lines.append(f"- {row['task_id']}: {row['status']}；原始声明：{row.get('declared_status', row['status'])}；完整送达检查：{row.get('read_delivery', 'unreported')}；文件覆盖声明：{row.get('file_coverage_statement', 'unreported')}；{row.get('reason', '')}")
    lines.extend(["## 已接受发现", ""])
    if not validation["accepted"]:
        lines.append("无。")
    for entry in validation["accepted"]:
        item = entry["finding"]
        lines.append(f"- **{labels[item['severity']]}** `{item['path']}:{item['line']}` — {item['description']}")
    lines.extend(["", "## 已拒绝发现", ""])
    if not validation["rejected"]:
        lines.append("无。")
    for entry in validation["rejected"]:
        lines.append(f"- 候选 {entry['index']}：{'；'.join(entry['reasons'])}")
    for category, label in (("forward_risks", "前瞻风险（非当前确认缺陷）"), ("assumptions", "未确认假设"), ("questions", "待用户决策的问题")):
        lines.extend(["", f"## {label}", ""])
        for entry in validation.get(category, {}).get("accepted", []):
            item = entry["observation"]
            lines.append(f"### {item.get('title') or item['id']}")
            for key in ("current_fact", "trigger", "impact", "low_regret_action", "statement", "basis", "question", "decision_impact"):
                if item.get(key):
                    captions = {"current_fact": "当前事实", "trigger": "变化触发条件", "impact": "影响范围", "low_regret_action": "低代价建议", "statement": "假设", "basis": "依据与不确定性", "question": "问题", "decision_impact": "对审查与方案的影响"}
                    lines.append(f"- {captions[key]}：{item[key]}")
    if validation.get("decisions"):
        lines.extend(["", "## 已记录答复（来源声明，非用户身份认证）", ""])
        for entry in validation["decisions"]["accepted"]:
            item = entry["answer"]
            lines.append(f"- {item['question_id']}：{item['answer']}；记录人：{item['recorded_by']}；来源：{item['source_note']}")
    if validation.get("traceability"):
        matrix = validation["traceability"]
        lines.extend(["", "## Feature / Testcase 追溯矩阵", "", matrix["interpretation"], ""])
        for row in matrix["rows"]:
            lines.append(f"- {row['kind']} / {row['id']}：{row['title']}；{row['status']}；执行：{row['facets']['execution']['state']}；未审查方面：{', '.join(row['unreviewed_facets']) or '无'}")
    return "\n".join(lines) + "\n"


def report_topics(accepted: list[dict[str, Any]], validation: dict[str, Any]) -> list[list[tuple[str, dict[str, Any]]]]:
    """Group only explicit, task-local associations; never merge by wording or path."""
    categories = ("forward_risks", "assumptions", "questions")
    rows = [("findings", entry) for entry in accepted] + [
        (kind, entry) for kind in categories for entry in validation.get(kind, {}).get("accepted", [])
    ]

    def item(kind, row):
        return row["finding" if kind == "findings" else "observation"]

    def binding(value, position):
        task, topic = value.get("task_id"), value.get("topic_id")
        if isinstance(task, str) and task and isinstance(topic, str) and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", topic):
            return (task, topic)
        return (position,)

    keys = [binding(item(kind, entry), i) for i, (kind, entry) in enumerate(rows)]
    targets = {}
    for i, (kind, entry) in enumerate(rows):
        value = item(kind, entry)
        if kind in {"assumptions", "questions"} and isinstance(value.get("id"), str) and isinstance(value.get("task_id"), str):
            targets[(kind, value["task_id"], value["id"])] = i
    owners = {}
    for i, (kind, entry) in enumerate(rows):
        if kind != "forward_risks":
            continue
        risk = item(kind, entry)
        task = risk.get("task_id")
        if not isinstance(task, str) or not task:
            continue
        for category, field in (("assumptions", "assumption_ids"), ("questions", "question_ids")):
            refs = risk.get(field)
            for identity in refs if isinstance(refs, list) else ():
                target = targets.get((category, task, identity)) if isinstance(identity, str) else None
                if target is not None:
                    owners.setdefault(target, set()).add(keys[i])
    for i, owner_keys in owners.items():
        if len(keys[i]) == 1 and len(owner_keys) == 1:
            keys[i] = next(iter(owner_keys))
    groups = {}
    for key, row in zip(keys, rows):
        groups.setdefault(key, []).append(row)
    return list(groups.values())


def html_report(validation: dict[str, Any]) -> str:
    """Render a self-contained, reviewable HTML report without web dependencies."""
    if (validation.get('native_completion_gate') or {}).get('purpose')=='facet_predecessor_check_only':
        raise ReviewError('后续阶段前置校验仅用于内部准入，不能发布为最终审查报告')
    severity_order = ("critical", "high", "medium", "low")
    accepted = sorted(
        validation["accepted"],
        key=lambda entry: (
            severity_order.index(str(entry["finding"].get("severity", "low")).lower())
            if str(entry["finding"].get("severity", "low")).lower() in severity_order else len(severity_order),
            entry.get("index", 0),
        ),
    )
    rejected = validation["rejected"]
    severity_labels = {"critical": "严重", "high": "高", "medium": "中", "low": "低"}
    evidence_labels = {"source": "源码", "compiler": "编译器", "topology": "拓扑", "profile": "性能剖析", "test_or_log": "测试或日志", "ticket": "问题单"}

    def text(value: Any) -> str:
        return escape(str(value), quote=True).replace("\n", "<br>")

    def finding_card(entry: dict[str, Any], show_title: bool = True) -> str:
        finding = entry["finding"]
        severity = str(finding.get("severity", "unknown")).lower()
        evidence = finding.get("evidence", [])
        evidence_rows = "".join(
            "<li><code>{kind}</code> <span>{path}:{line}</span><p>{detail}</p></li>".format(
                kind=text(evidence_labels.get(item.get("kind"), "证据")), path=text(item.get("path", "-")),
                line=text(item.get("line", "-")), detail=text(item.get("detail", "")),
            ) for item in evidence
        ) or "<li class=\"muted\">未提供证据</li>"
        title = finding.get("title") or finding.get("description", "").split("\n", 1)[0]
        return """<article class=\"finding severity-{severity_class}\">
  <header><span class=\"severity\">{severity}</span>{heading}<code>{path}:{line}</code></header>
  <p class=\"description\">{description}</p>
  <details class=\"evidence-panel\"><summary>证据（{evidence_count} 项）</summary><ul class=\"evidence\">{evidence}</ul></details>
</article>""".format(
            severity_class=text(severity), severity=text(severity_labels.get(severity, "未知")),
            heading=f"<h3>{text(title)}</h3>" if show_title else "",
            path=text(finding.get("path", "-")), line=text(finding.get("line", "-")),
            description=text(finding.get("description", "")), evidence=evidence_rows,
            evidence_count=len(evidence) if isinstance(evidence, list) else 0,
        )

    def quick_card(entry: dict[str, Any]) -> str:
        finding = entry["finding"]
        quick = finding.get("quick_solution")
        if not isinstance(quick, dict):
            return ""
        steps = "".join(f"<li>{text(step)}</li>" for step in quick["steps"])
        assumption = f"<p><b>适用假设：</b>{text(quick['assumption'])}</p>" if quick.get("assumption") else ""
        title = finding.get("title") or finding.get("description", "").split("\n", 1)[0]
        return """<details class=\"quick\"><summary><span class=\"priority\">{priority}</span><strong>{title}</strong><code>{path}:{line}</code></summary>
<p class=\"description\">{summary}</p><h3>实施步骤</h3><ol>{steps}</ol><p><b>预期收益：</b>{benefit}</p><p><b>最小验证：</b>{validation}</p>{assumption}</details>""".format(
            priority=text(quick["priority"]), title=text(title), path=text(finding.get("path", "-")), line=text(finding.get("line", "-")),
            summary=text(quick["summary"]), steps=steps, benefit=text(quick["benefit"]), validation=text(quick["validation"]), assumption=assumption,
        )

    quick_cards = "".join(quick_card(entry) for entry in accepted) or "<p class=\"empty\">当前没有可在不增加规划假设的前提下立即执行的建议。</p>"
    rejected_rows = "".join(
        "<li><strong>候选 {index}</strong><br>{reasons}</li>".format(
            index=text(entry.get("index", "-")), reasons=text("；".join(entry.get("reasons", []))),
        ) for entry in rejected
    ) or "<li class=\"empty\">没有被拒绝的发现。</li>"
    rendered_fingerprint = text(validation.get("manifest_fingerprint", "-"))
    context = validation.get("report_context", {})
    report_note = f'<p class="notice">{text(context["presentation_note"])}</p>' if context.get("presentation_note") else ""
    scope_labels = {"diff": "变更审查", "full": "全量审查"}
    counts = {severity: sum(1 for entry in accepted if entry["finding"].get("severity") == severity) for severity in severity_order}
    metrics = "".join(
        '<div class="metric severity-{severity}"><b>{count}</b><span>{label}发现</span></div>'.format(
            severity=severity, count=counts[severity], label=severity_labels[severity],
        ) for severity in severity_order
    )
    include_patterns = context.get("include_patterns") or []
    review_info = (
        ("项目路径", context.get("repository", "-")), ("版本管理", context.get("vcs", "-")),
        ("审查模式", f"{context.get('scenario_title', '-')} ({context.get('scenario', '-')})"),
        ("审查范围", scope_labels.get(context.get("scan_scope"), context.get("scan_scope", "-"))),
        ("比较起点", context.get("from") or "未设置（全量审查）"), ("目标版本", context.get("to", "-")),
        ("任务 / 文件", f"{context.get('task_count', '-')} / {context.get('file_count', '-')}"),
        ("路径过滤", ", ".join(include_patterns) if include_patterns else "未设置"),
        ("背景材料", "已提供" if context.get("background_status") == "provided" else "未提供"),
        ("固定目标版本", context.get("resolved_target", "未固定")),
        ("快照指纹", context.get("snapshot_id", "未绑定")),
        ("快照路径", context.get("snapshot_root", "未绑定")),
    )
    info_rows = "".join(f"<dt>{text(label)}</dt><dd>{text(value)}</dd>" for label, value in review_info)
    ledger = validation.get("completion", {})
    state_labels = {"complete": "全部任务已返回有效完成记录", "partial": "部分完成", "incomplete": "未完成", "no_tasks": "无审查任务", "unverified": "完成度未验证", "completed": "已完成", "missing": "未返回", "failed": "失败", "skipped": "跳过", "invalid": "记录无效"}
    delivery_labels = {'verified':'已核对完整送达（不代表理解或同时保留上下文）', 'incomplete':'完整送达证据不足', 'unreported':'未提供独立读取证明'}
    completion_rows = "".join(f"<li><code>{text(row['task_id'])}</code>：{text(state_labels.get(row['status'], row['status']))}；原始声明：{text(state_labels.get(row.get('declared_status', row['status']), row.get('declared_status', row['status'])))}；完整送达检查：{text(delivery_labels.get(row.get('read_delivery', 'unreported'), '未验证'))}；审查人：{text(row.get('reviewer') or '-')}；文件覆盖声明：{'已提供（声明不是读取证明）' if row.get('file_coverage_statement') == 'reported' else '未提供'}；{text(row.get('reason', ''))}</li>" for row in ledger.get("tasks", []))
    completion_html = f"<section><h2>审查完成度：{text(state_labels.get(ledger.get('status', 'unverified'), '完成度未验证'))}</h2><p>零发现不代表全部任务已审查；有效完成记录也不等同于技术结论正确。</p><p>{text(ledger.get('input_integrity_error', ''))}</p><details><summary>任务状态与待续审记录</summary><ul>{completion_rows}</ul><p>无效外部结果：{len(ledger.get('invalid_results', []))}</p></details></section>"
    native_completion_html=''
    if validation.get('native_completion_gate') is not None:
        from native_report_gate import html as native_gate_html
        native_completion_html=native_gate_html(validation['native_completion_gate'])
    fields = {
        "forward_risks": (("current_fact", "当前事实"), ("trigger", "变化触发条件"), ("impact", "影响范围"), ("low_regret_action", "低代价建议")),
        "assumptions": (("statement", "假设"), ("basis", "依据与不确定性")),
        "questions": (("question", "问题"), ("decision_impact", "对审查与方案的影响")),
    }
    labels = {"findings": "已接受发现", "forward_risks": "前瞻风险（非当前确认缺陷）", "assumptions": "未确认假设", "questions": "待用户决策的问题"}
    decisions = validation.get("decisions", {})
    answers_by_question = {}
    decision_html = ""
    if decisions:
        from forward_review import decision_template
        expected = decision_template(validation, fingerprint)
        if any(decisions.get(key) != expected[key] for key in ("manifest_fingerprint", "validation_fingerprint")):
            raise ReviewError("答复绑定的审查结果已改变；请重新记录 decisions")
        answers_by_question = {entry['answer']['question_id']: entry['answer'] for entry in decisions.get('accepted', [])}
        rejected_answers = "".join(f"<li>答复 {text(entry['index'])}：{text('；'.join(entry['reasons']))}</li>" for entry in decisions.get("rejected", []))
        decision_html = f"<section><h2>已记录答复 · {len(answers_by_question)}</h2><p>答复附在对应问题下。来源由提交者声明，未认证用户身份；记录答复不等于问题已修复、风险已验证或授权实施改动。</p><p>待答问题：{text(', '.join(decisions.get('unanswered_question_ids', [])) or '无')}</p><details><summary>答复校验拒绝记录</summary><ul>{rejected_answers}</ul></details></section>"

    def observation_card(category, entry, show_title=True):
        item = entry["observation"]
        title_field = {"assumptions": "statement", "questions": "question"}.get(category) if not show_title else None
        body = "".join(f"<p><b>{text(caption)}：</b>{text(item.get(key, ''))}</p>" for key, caption in fields[category] if key != title_field)
        if category == "forward_risks":
            proof = "".join(f"<li>{text(row.get('path', '-'))}:{text(row.get('line', '-'))} {text(row.get('detail', ''))}</li>" for row in item.get("evidence", []))
            body += f"<details><summary>当前事实证据（默认折叠）</summary><ul>{proof}</ul></details>"
            body += f"<p class=\"muted\">关联假设：{text(', '.join(item.get('assumption_ids', [])) or '无')}；关联问题：{text(', '.join(item.get('question_ids', [])) or '无')}</p>"
        if category == "questions" and item.get("id") in answers_by_question:
            answer = answers_by_question[item["id"]]
            body += f'<div class="recorded-answer"><p><b>已记录答复：</b>{text(answer["answer"])}</p><details><summary>答复来源</summary><p>记录人：{text(answer["recorded_by"])}；来源：{text(answer["source_note"])}</p></details></div>'
        heading = f"<h3>{text(item.get('title') or item.get('id'))}</h3>" if show_title and category == "forward_risks" else ""
        return f'<div class="finding kind-{category}"><p class="kind">{labels[category]}</p>{heading}{body}<p class="muted">任务：{text(item.get("task_id"))}；观察：{text(item.get("id"))}</p></div>'

    cards = []
    topics = report_topics(accepted, validation)
    for items in topics:
        kind, first = items[0]
        lead = first["finding" if kind == "findings" else "observation"]
        title = lead.get("title") or lead.get("question") or lead.get("statement") or lead.get("id") or lead.get("description", "").split("\n", 1)[0]
        body = "".join(finding_card(entry, i != 0) if category == "findings" else observation_card(category, entry, i != 0)
                       for i, (category, entry) in enumerate(items))
        cards.append(f'<section class="topic"><header><h3>{text(title)}</h3><span>{len(items)} 条记录</span></header>{body}</section>')
    topic_html = ''.join(cards) or '<p class="empty">没有通过验证的发现或观察。</p>'
    category_totals = ' · '.join(f'{label} · {len(accepted) if kind == "findings" else len(validation.get(kind, {}).get("accepted", []))}' for kind, label in labels.items())
    rejected_sections = []
    for category in fields:
        group = validation.get(category, {})
        rejected_observations = "".join(f"<li>{text(entry['observation'].get('id', '-'))}：{text('；'.join(entry['reasons']))}</li>" for entry in group.get("rejected", []))
        if rejected_observations:
            rejected_sections.append(f"<details><summary>{labels[category]} · {len(group['rejected'])} 项未通过校验</summary><ul>{rejected_observations}</ul></details>")
    prospective_rejected_html = ''.join(rejected_sections)
    matrix_html = ""
    if validation.get("traceability"):
        matrix = validation["traceability"]
        labels = {"Implemented": "已关联实现", "Partial": "部分关联", "Missing": "范围内缺失", "Unverified": "未确认"}
        facet_labels = {"implementation": "实现", "testcase": "关联 Testcase", "regression": "回归入口", "checker": "checker / assertion", "coverage": "coverage", "execution": "关联用例执行"}
        states = {"present": "已关联", "stub": "空桩 / 不完整行为", "missing": "全范围未找到", "unverified": "未确认", "passed": "制品记录通过", "failed": "制品记录失败", "not_run": "制品记录未运行"}
        metrics_html = "".join(f"<div class=\"metric\"><b>{matrix['counts'][state]}</b><span>{labels[state]}</span></div>" for state in labels)
        execution_html = "；".join(f"{states[state]}：{matrix.get('execution_counts', {}).get(state, 0)}" for state in ("passed", "failed", "not_run", "unverified"))
        rows_html = []
        order = {state: number for number, state in enumerate(("Missing", "Partial", "Unverified", "Implemented"))}
        for row in sorted(matrix["rows"], key=lambda value: (order[value["status"]], value["kind"], value["id"])):
            details = []
            for field, facet in row["facets"].items():
                proofs = "".join(f"<li><code>{text(proof.get('path', '-'))}:{text(proof.get('line', '-'))}</code> {text(proof.get('detail', ''))}</li>" for claim in facet["contributions"] for proof in claim.get("evidence", []))
                details.append(f"<li><b>{facet_labels[field]}：{states[facet['state']]}</b><p>{text('；'.join(facet['reasons']))}</p><ul>{proofs}</ul></li>")
            authority = row["authority"]
            origin = f"{authority['path']} / {authority['context']} / {authority['id_cell']}"
            identity_note = ""
            if authority.get("id_origin") == "source_locator_not_business_id":
                identity_note = "<p>标识：内容版本绑定的内部源位置标识，不是项目业务 ID。</p>"
            context_proofs = "".join(
                f"<li>原始章节行 {text(parent['row'])}：{text(parent['reason'])}<ul>" +
                "".join(f"<li><code>{text(cell['cell'])}</code> {text(cell['value'])}</li>" for cell in parent['fields']) +
                "</ul></li>" for parent in authority.get("source_context", []))
            mapping_details = identity_note + (f"<p>行声明：{text(authority.get('mapping_reason', ''))}</p><ul>{context_proofs}</ul>" if "mapping_reason" in authority else "")
            if "source_selection" in authority:
                mapping_details += f"<p>子条目原文选择：<code>{text(json.dumps(authority['source_selection'], ensure_ascii=False))}</code></p><p>拆分理由：{text(authority['part_reason'])}。明确声明不等于业务身份已确认。</p>"
            pending = "、".join(facet_labels[field] for field in row["unreviewed_facets"]) or "无"
            color = {"Implemented": "low", "Partial": "medium", "Missing": "high", "Unverified": "unknown"}[row["status"]]
            line_hits = "".join(f"<li><code>{text(record['path'])}:{text(record['line'])}</code>：{text(record['hits'])} 次（{text(record['artifact'])}）</li>" for record in row.get("line_coverage", []))
            line_panel = f"<details><summary>动态行计数（不等于需求覆盖）</summary><ul>{line_hits}</ul></details>" if line_hits else ""
            rows_html.append(f"<article class=\"finding severity-{color}\"><header><span class=\"severity\">{labels[row['status']]}</span><h3>{text(row['title'])}</h3><code>{text(row['kind'])}/{text(row['id'])}</code></header><p>执行：{states[row['facets']['execution']['state']]}；未审查方面：{text(pending)}</p><p>关联 Testcase：{text(', '.join(row['testcase_ids']) or '无有效关联')}</p><details><summary>链路、权威版本与证据（默认折叠）</summary><p>{text(origin)}</p><p>内容版本：<code>{text(authority['content_version'])}</code></p>{mapping_details}<ul>{''.join(details)}</ul></details>{line_panel}</article>")
        row_audits = []
        roles = {"item": "条目", "context": "章节 / 背景", "header": "表头"}
        for audit in matrix.get("authority_row_audit", []):
            context = audit["context"]
            records = "".join(f"<tr><td>{text(entry['row'])}</td><td>{roles[entry['role']]}</td><td>{text(', '.join(entry['cells']))}</td><td>{text(entry['reason'])}" +
                              (f"<details><summary>显式拆分：{text(entry['item_count'])} 个子条目</summary><pre>{text(json.dumps({'parts': entry['parts'], 'nonitem_spans': entry['nonitem_spans']}, ensure_ascii=False, indent=2))}</pre></details>" if "parts" in entry else "") +
                              "</td></tr>" for entry in context["row_dispositions"])
            counts = "；".join(f"{roles[role]}：{context['role_counts'][role]}" for role in roles)
            orphan_note = text(', '.join(str(number) for number in context.get('unreferenced_context_rows', [])) or '无')
            row_audits.append(f"<details><summary>原始行去向 · {text(audit['path'])} · {text(context.get('sheet', context.get('table_index', '-')))}</summary><p>{counts}；非空行：{context['populated_row_count']}。声明通过完整性检查，不证明身份分类正确；章节 / 背景仍保留于原始库存，不等同于已审查。没有条目关联的背景行：{orphan_note}；必要时确认其是否独立要求。</p><table><thead><tr><th>原始行</th><th>声明身份</th><th>原始单元格</th><th>声明理由</th></tr></thead><tbody>{records}</tbody></table></details>")
        matrix_rejected_rows = "".join(f"<li>{text(item.get('item_kind', '-'))}/{text(item.get('item_id', '-'))}：{text('；'.join(item['reasons']))}</li>" for item in matrix["rejected_observations"])
        artifact_audit = matrix.get("execution_artifact_audit", [])
        run_audit_html = ""
        if artifact_audit:
            lines = []
            for artifact in artifact_audit:
                outcome = (f"已匹配 {artifact['matched']} / {artifact['recorded']}；不在权威清单 {artifact['outside_inventory']}"
                           if artifact["status"] == "validated" else f"拒绝：{text(artifact['reason'])}")
                lines.append(f"<li><code>{text(artifact['path'])}</code>：{outcome}</li>")
            failures = sum(artifact["status"] == "rejected" for artifact in artifact_audit)
            run_audit_html = f"<details><summary>运行制品汇入 · {len(artifact_audit)} 份，{failures} 份拒绝</summary><ul>{''.join(lines)}</ul><p>没有出现在所选制品中的 Testcase 不等于未运行。</p></details>"
        coverage_audit = matrix.get("line_coverage_audit", [])
        if coverage_audit:
            lines = []
            for artifact in coverage_audit:
                outcome = (f"{artifact['files']} 个源文件；{artifact['hit_lines']} / {artifact['measured_lines']} 行有命中；未映射文件 {artifact['unmapped_files']}"
                           if artifact["status"] == "validated" else f"拒绝：{text(artifact['reason'])}")
                lines.append(f"<li><code>{text(artifact['path'])}</code>：{outcome}</li>")
            failures = sum(artifact["status"] == "rejected" for artifact in coverage_audit)
            run_audit_html += f"<details><summary>动态行覆盖制品 · {len(coverage_audit)} 份，{failures} 份拒绝</summary><ul>{''.join(lines)}</ul><p>未导出的行不等于零命中；行命中不代表 Feature 功能覆盖或 Testcase 通过。</p></details>"
        policy = matrix["policy"]
        metrics_html += f"<p>Testcase 执行统计（不重复计入 Feature）：{execution_html}</p>"
        matrix_html = f"<section><h2>Feature / Testcase 追溯矩阵</h2><p>逐项审查记录：{'全部必要方面均有记录' if matrix['status'] == 'complete' else '尚有未审查方面、无效观察或拒绝的制品'}；范围：{text(matrix['scan_scope'])}。</p><p>{text(matrix['interpretation'])}</p><p>要求执行验收：{'是' if policy['require_execution'] else '否（实现状态仅指静态链）'}；期望配置：{text(policy.get('expected_run_configuration') or '未声明')}</p><details><summary>本次闭环要求</summary><p>{text(json.dumps(policy['required_facets'], ensure_ascii=False))}</p></details><div class=\"summary\">{metrics_html}</div>{run_audit_html}{''.join(rows_html)}{''.join(row_audits)}<details><summary>无效追溯观察（{len(matrix['rejected_observations'])}）</summary><ul>{matrix_rejected_rows}</ul></details></section>"
    return f"""<!doctype html>
<html lang=\"zh-CN\">
<head>
<meta charset=\"utf-8\">
<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">
<title>芯片审查报告</title>
<style>
:root {{ color-scheme: light; --ink:#18212f; --muted:#657184; --line:#dde3eb; --panel:#fff; --page:#f5f7fb; --blue:#2563eb; --high:#c2410c; --medium:#a16207; --low:#047857; --critical:#b91c1c; }}
* {{ box-sizing:border-box; }} body {{ margin:0; background:var(--page); color:var(--ink); font:15px/1.55 Inter, ui-sans-serif, system-ui, -apple-system, "Microsoft YaHei", sans-serif; }}
main {{ max-width:1040px; margin:0 auto; padding:48px 24px 72px; }} .hero {{ background:linear-gradient(125deg,#15223a,#263f6b); color:#fff; border-radius:18px; padding:32px; box-shadow:0 18px 42px #18212f24; }}
.eyebrow {{ margin:0 0 8px; color:#b9d4ff; font-size:12px; font-weight:700; letter-spacing:.12em; text-transform:uppercase; }} h1 {{ margin:0; font-size:30px; line-height:1.2; }} .fingerprint {{ margin:18px 0 0; color:#d8e7ff; font-size:13px; overflow-wrap:anywhere; }}
.summary {{ display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:12px; margin:20px 0 24px; }} .metric {{ background:var(--panel); border:1px solid var(--line); border-top:4px solid var(--blue); border-radius:14px; padding:16px 18px; }} .metric b {{ display:block; font-size:28px; line-height:1; }} .metric span {{ color:var(--muted); font-size:13px; }} .metric.severity-critical {{ border-top-color:var(--critical); }} .metric.severity-high {{ border-top-color:var(--high); }} .metric.severity-medium {{ border-top-color:var(--medium); }} .metric.severity-low {{ border-top-color:var(--low); }}
.review-info {{ background:var(--panel); border:1px solid var(--line); border-radius:14px; padding:18px 20px; }} .review-info dl {{ display:grid; grid-template-columns:150px minmax(0,1fr); gap:8px 16px; margin:0; }} .review-info dt {{ color:var(--muted); font-weight:700; }} .review-info dd {{ margin:0; overflow-wrap:anywhere; }}
h2 {{ margin:32px 0 12px; font-size:20px; }} .finding,.quick {{ background:var(--panel); border:1px solid var(--line); border-left:5px solid var(--blue); border-radius:12px; padding:18px 20px; margin:12px 0; box-shadow:0 3px 12px #18212f0b; }} .finding header {{ display:flex; align-items:center; gap:10px; flex-wrap:wrap; }} .finding header h3 {{ color:var(--ink); font-size:16px; letter-spacing:0; text-transform:none; margin:0; flex:1 1 240px; }} .quick {{ border-left-color:#7c3aed; }} .priority {{ display:inline-block; padding:3px 8px; border-radius:999px; background:#ede9fe; color:#5b21b6; font-size:12px; font-weight:800; margin-right:8px; }}
.severity {{ padding:3px 8px; border-radius:999px; background:#dbeafe; color:#1d4ed8; font-size:12px; font-weight:800; }} .severity-high {{ border-left-color:var(--high); }} .severity-high .severity {{ background:#ffedd5; color:#9a3412; }} .severity-critical {{ border-left-color:var(--critical); }} .severity-critical .severity {{ background:#fee2e2; color:#991b1b; }} .severity-medium {{ border-left-color:var(--medium); }} .severity-medium .severity {{ background:#fef3c7; color:#854d0e; }} .severity-low {{ border-left-color:var(--low); }} .severity-low .severity {{ background:#d1fae5; color:#065f46; }}
code {{ font:12px/1.4 ui-monospace,SFMono-Regular,Menlo,monospace; overflow-wrap:anywhere; }} .description {{ margin:13px 0; }} h3 {{ margin:14px 0 4px; color:var(--muted); font-size:12px; letter-spacing:.06em; text-transform:uppercase; }} .evidence {{ margin:12px 0 0; padding-left:20px; }} .evidence p {{ margin:2px 0 8px; color:var(--muted); }}
.topic {{ background:var(--panel); border:1px solid var(--line); border-radius:16px; padding:16px 20px; margin:14px 0; }} .topic>header {{ display:flex; flex-wrap:wrap; gap:8px 14px; align-items:baseline; }} .topic>header h3 {{ font-size:18px; letter-spacing:0; color:var(--ink); margin:0; flex:1; }} .topic>header span,.topic .kind {{ color:var(--muted); font-size:12px; font-weight:700; }} .topic .finding {{ box-shadow:none; }} .topic .kind {{ margin:0; }} .notice {{ background:#fff3cf; border-radius:9px; padding:10px 14px; }}
.finding.kind-forward_risks {{ border-left-color:#7c3aed; }} .finding.kind-questions {{ border-left-color:#a16207; }} .finding.kind-assumptions {{ border-left-color:#64748b; }}
.recorded-answer {{ margin-top:12px; padding:8px 14px; border:1px solid var(--line); border-radius:9px; background:#f8fafc; }} .recorded-answer details {{ padding:8px 12px; }}
details {{ background:var(--panel); border:1px solid var(--line); border-radius:12px; padding:14px 18px; }} summary {{ cursor:pointer; font-weight:700; }} .evidence-panel {{ margin-top:14px; background:#f8fafc; box-shadow:none; }} .quick summary {{ display:flex; align-items:center; gap:8px; flex-wrap:wrap; }} details ul {{ margin:12px 0 0; padding-left:20px; }} .empty,.muted {{ color:var(--muted); }} footer {{ color:var(--muted); font-size:12px; margin-top:36px; }} @media (max-width:560px) {{ main {{ padding:24px 14px 48px; }} .hero {{ padding:24px; }} .summary {{ grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px; }} .review-info dl {{ grid-template-columns:1fr; gap:2px; }} .review-info dd {{ margin-bottom:8px; }} }}
</style>
</head>
<body><main>
<section class=\"hero\"><p class=\"eyebrow\">已校验审查发现</p><h1>芯片审查报告</h1><p class=\"fingerprint\">任务指纹：<code>{rendered_fingerprint}</code></p></section>
<section class=\"summary\">{metrics}</section>
{report_note}
<section class=\"review-info\"><h2>本次审查信息</h2><dl>{info_rows}</dl></section>
{completion_html}
{native_completion_html}
<section><h2>审查主题 · {len(topics)}</h2><p class=\"muted\">{category_totals}。主题归并仅改变展示；不改变发现的级别、校验结论或统计。</p>{topic_html}</section>
<section><h2>快速解决建议</h2>{quick_cards}</section>
{decision_html}
{matrix_html}
<section><h2>验证拒绝记录</h2><details><summary>{len(rejected)} 项未通过结构与证据校验</summary><ul>{rejected_rows}</ul></details>{prospective_rejected_html}</section>
<footer>本报告由 chip-review 根据审查任务与证据校验结果生成。它不替代仿真、回归或人工签核。</footer>
</main></body></html>
"""


def load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ReviewError(f"cannot read JSON {path}: {exc}") from exc


def write_output(value: str, output: str | None) -> None:
    if output:
        Path(output).parent.mkdir(parents=True, exist_ok=True)
        Path(output).write_text(value, encoding="utf-8")
    else:
        sys.stdout.write(value)


def check_evidence_output(output: str | None) -> None:
    if output and (Path(output).exists() or Path(output).is_symlink()):
        raise ReviewError('evidence 输出已存在；使用新的会话路径，不能覆盖旧证据')


def write_evidence_output(value: str, output: str | None) -> None:
    """Publish complete read-only evidence without replacing any existing path."""
    if output is None:
        sys.stdout.write(value)
        return
    check_evidence_output(output)
    target=Path(output)
    temporary=None
    try:
        target.parent.mkdir(parents=True,exist_ok=True)
        descriptor,temporary=tempfile.mkstemp(prefix='.ccr-evidence-',suffix='.pending',dir=target.parent)
        with os.fdopen(descriptor,'w',encoding='utf-8') as stream:
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary,0o444)
        os.link(temporary,target)
    except OSError as error:
        raise ReviewError('不能原子保存 evidence（不覆盖原目标）：'+str(error)) from error
    finally:
        if temporary is not None:Path(temporary).unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    prepare = subparsers.add_parser("prepare", help="create deterministic diff-review or full-scan tasks from Git or SVN")
    prepare.add_argument("--repo", default=".")
    prepare.add_argument("--vcs", choices=("auto", "git", "svn"), default="auto")
    prepare.add_argument("--from", dest="from_ref", help="base revision; required by diff-review scenarios")
    prepare.add_argument("--to", dest="to_ref", required=True)
    prepare.add_argument("--scenario", choices=sorted(SCENARIOS), required=True)
    prepare.add_argument("--background-file")
    prepare.add_argument("--review-brief", help="JSON review commissioning record created or confirmed by the user/agent")
    prepare.add_argument("--include", action="append", default=[], help="repository-relative path glob to include; may be repeated")
    prepare.add_argument("--max-files-per-task", type=int, default=FULL_SCAN_MAX_FILES, help="full-scan context bound")
    prepare.add_argument("--max-source-lines-per-task", type=int, default=FULL_SCAN_MAX_LINES, help="full-scan context bound")
    prepare.add_argument("--max-source-bytes-per-task", type=int, default=FULL_SCAN_MAX_BYTES, help="full-scan input byte budget (raw UTF-8 or expanded XLSX projection); not a token guarantee; files remain whole")
    prepare.add_argument("--output")
    prepare.add_argument("--include-unversioned", action="store_true", help="explicitly include nonignored unversioned WORKING files")
    prepare.add_argument("--artifact", action="append", default=[], help="capture an external/current runtime artifact as immutable evidence")
    prepare.add_argument("--snapshot-dir", type=Path, help="snapshot storage parent (default repo/.chip-review/snapshots)")
    prepare.add_argument("--trace-scope", choices=("diff", "full"), help="traceability changed-impact or full-list scope; default diff")
    prepare.add_argument("--allow-unverified-reads", action="store_true", help="explicit legacy/manual structural-test mode; result declarations do not prove whole-file delivery")
    evidence = subparsers.add_parser("evidence", help="execute an isolated pyslang MCP query and save immutable evidence")
    evidence.add_argument("--repo", default=".")
    evidence.add_argument("--filelist")
    evidence.add_argument("--file", dest="files", action="append")
    evidence.add_argument("--top", dest="tops", action="append", help="explicit project top module; repeat when needed")
    evidence.add_argument("--tool", choices=("pyslang_get_diagnostics", "pyslang_get_project_summary"), default="pyslang_get_diagnostics")
    evidence.add_argument("--output")
    evidence.add_argument("--tasks", help="bind compiler execution to the prepared target snapshot; required for review acceptance")
    evidence.add_argument("--startup-timeout", type=float, default=30, help="MCP initialization deadline in seconds")
    evidence.add_argument('--filelist-root-env',action='append',default=[],help='project NAME or NAME=snapshot-relative-directory; requires --tasks')
    evidence.add_argument('--filelist-prefix-env',action='append',default=[],help='project *_PREFIX=literal_identifier; requires --tasks')
    evidence.add_argument("--request-timeout", type=float, default=120, help="MCP tool deadline in seconds")
    evidence.add_argument("--total-timeout", type=float, default=180, help="MCP session lifetime in seconds")
    validate = subparsers.add_parser("validate", help="validate model findings against prepared tasks")
    validate.add_argument("--tasks", required=True)
    validate.add_argument("--findings", required=True)
    validate.add_argument("--evidence", action="append", default=[], help="chip-review evidence JSON; may be repeated")
    validate.add_argument("--authority", help="snapshot-bound authority inventory for a full row-accounted traceability matrix")
    validate.add_argument("--output")
    collect = subparsers.add_parser("collect", help="merge child-reviewer findings JSON for one validation pass")
    collect.add_argument("--findings", action="append", required=True, help="child findings JSON; may be repeated")
    collect.add_argument("--tasks", help="manifest for task-result binding and completion ledger")
    collect.add_argument("--output")
    status = subparsers.add_parser("status", help="check task completion and list remaining tasks for resume")
    status.add_argument("--tasks", required=True)
    status.add_argument("--result", action="append", default=[], help="one final task-result file per task")
    status.add_argument("--output")
    dispatch = subparsers.add_parser("dispatch", help="checked paginated task index or complete pending-task detail; never a replacement manifest")
    dispatch.add_argument("--tasks", required=True)
    dispatch.add_argument("--result", action="append", default=[], help="same selected final envelopes as status")
    dispatch.add_argument("--task", help="one remaining task ID for full task detail")
    dispatch.add_argument("--offset", type=int, default=0)
    dispatch.add_argument("--limit", type=int, default=20, help="index rows requested (1-200), output additionally bounded to 48 KiB")
    dispatch.add_argument("--all-tasks", action="store_true", help="index inventory including completed tasks; not a rescheduling queue")
    dispatch.add_argument("--expect-ledger", help="require the ledger fingerprint from the first page; refuse shifted queues")
    dispatch.add_argument("--output")
    trace_dispatch = subparsers.add_parser("trace-dispatch", help="recompute paginated authority/facet backlog from original envelopes and proofs; not LLM execution")
    trace_dispatch.add_argument("--tasks", required=True)
    trace_dispatch.add_argument("--authority", required=True)
    trace_dispatch.add_argument("--plan", help="verified frozen owner-assignment plan; not completed review")
    trace_dispatch.add_argument("--task", help="only this original owner's assigned pending facets; requires --plan; retains global counts")
    trace_dispatch.add_argument("--result", action="append", default=[])
    trace_dispatch.add_argument("--evidence", action="append", default=[])
    trace_dispatch.add_argument("--offset", type=int, default=0)
    trace_dispatch.add_argument("--limit", type=int, default=20)
    trace_dispatch.add_argument("--expect-state")
    trace_dispatch.add_argument("--index-only", action="store_true", help="small primary-agent index; retrieve full item from authority page at authority_index before review")
    trace_dispatch.add_argument("--output")
    trace_plan = subparsers.add_parser("trace-plan", help="validate explicit authority/facet to original source-owner planning; never completion")
    trace_plan.add_argument("--tasks", required=True)
    trace_plan.add_argument("--authority", required=True)
    trace_plan_inputs = trace_plan.add_mutually_exclusive_group(required=True)
    trace_plan_inputs.add_argument("--spec")
    trace_plan_inputs.add_argument("--plan")
    trace_plan.add_argument("--output")
    trace_coordinate = subparsers.add_parser("trace-coordinate", help="cooperative local owner claims; no LLM start, expiry or completion")
    trace_coordinate.add_argument("--tasks", required=True)
    trace_coordinate.add_argument("--authority", required=True)
    trace_coordinate.add_argument("--plan", required=True)
    trace_coordinate.add_argument("--coord-dir", required=True)
    trace_coordinate.add_argument("--action", required=True, choices=("init", "status", "select", "claim", "release"))
    trace_coordinate.add_argument("--task")
    trace_coordinate.add_argument("--claim-id")
    trace_coordinate.add_argument("--reason")
    trace_coordinate.add_argument("--result", action="append", default=[])
    trace_coordinate.add_argument("--evidence", action="append", default=[])
    trace_coordinate.add_argument("--lock-timeout", type=float, default=5.0)
    source = subparsers.add_parser("source", help="read bound snapshot source without long-line truncation; not task completion")
    source.add_argument("--tasks", required=True)
    source.add_argument("--task", required=True)
    source.add_argument("--path", required=True)
    source.add_argument("--offset", type=int, default=0, help="Unicode character cursor, not line number")
    source.add_argument("--limit", type=int, default=12000)
    source.add_argument("--output")
    read_proof = subparsers.add_parser("read-proof", help="recompute full-file delivery from native owner session exports; not comprehension")
    read_proof.add_argument("--tasks", required=True)
    read_proof.add_argument("--task", required=True)
    read_proof.add_argument("--session-export", action="append", required=True)
    read_proof.add_argument("--owner-agent")
    read_proof.add_argument("--output")
    for checked_parser in (validate, collect, status, dispatch, trace_dispatch, trace_coordinate):
        checked_parser.add_argument("--read-proof", action="append", default=[])
        checked_parser.add_argument("--require-read-proof", action="store_true")
    import_run = subparsers.add_parser("import-run", help="convert raw JUnit outcomes with producer-recorded revision/configuration; no log-summary inference")
    import_run.add_argument("--junit", required=True, type=Path)
    import_run.add_argument("--id-map", type=Path, help="explicit testcase selector to authority ID mapping, if raw testcase_id properties are absent")
    import_run.add_argument("--output")
    quality_template = subparsers.add_parser("quality-template", help="create pending-only human adjudication JSON or offline workbench; never auto-label")
    quality_assess = subparsers.add_parser("quality-assess", help="check supplied human judgments and candidate-only metrics; no recall or benchmark acceptance")
    for quality_parser in (quality_template, quality_assess):
        quality_parser.add_argument("--tasks", required=True)
        quality_parser.add_argument("--validation", required=True)
        quality_parser.add_argument("--output")
    quality_template.add_argument("--format", choices=("json", "html"), default="json")
    quality_assess.add_argument("--labels", required=True)
    continuation = subparsers.add_parser("continuation-plan", help="audit a predecessor for an explicit NEW isolated attempt; no dispatch, claim release or session reuse")
    for option in ('predecessor','tasks','authority','output'):
        continuation.add_argument('--'+option,required=True,type=Path)
    continuation.add_argument('--predecessor-sha256',required=True)
    continuation.add_argument('--verify-plan',type=Path,help='recompute an existing plan; output must still be a new file')
    inherited_gate = subparsers.add_parser('continuation-gate',help='independently audit historical/current report admission; no dispatch or liveness assertion')
    for option in ('plan','tasks','authority','current','output'):
        inherited_gate.add_argument('--'+option,required=True,type=Path)
    inherited_gate.add_argument('--current-sha256',required=True)
    queue = subparsers.add_parser('continuation-queue',help='recompute bounded remaining-owner projections; no model dispatch or claim creation')
    queue.add_argument('--current',required=True,type=Path)
    queue.add_argument('--current-sha256',required=True)
    queue.add_argument('--task',help='inspect one original owner; only pending sources include a task draft')
    queue.add_argument('--offset',type=int,default=0);queue.add_argument('--limit',type=int,default=20)
    queue.add_argument('--expect-queue',help='require the same recomputed queue fingerprint between pages')
    handoff = subparsers.add_parser('continuation-facet-handoff',help='read-only original-owner facet handoff; no new-session execution authorization')
    handoff.add_argument('--current',required=True,type=Path)
    handoff.add_argument('--current-sha256',required=True)
    handoff.add_argument('--assignment',required=True,type=Path)
    handoff.add_argument('--assignment-sha256',required=True)
    handoff.add_argument('--task',required=True)
    facet_check = subparsers.add_parser('continuation-facet-preconditions',help='read-only audit of a retained facet claim; not final completion or dispatch permission')
    facet_check.add_argument('--current',required=True,type=Path)
    facet_check.add_argument('--current-sha256',required=True)
    facet_check.add_argument('--task',required=True)
    facet_check.add_argument('--claim-id',required=True)
    facet_delivery = subparsers.add_parser('continuation-facet-delivery-check',help='offline replay of a new-session delivery capsule; never review admission or claim release')
    facet_delivery.add_argument('--delivery',type=Path,required=True)
    facet_delivery.add_argument('--delivery-sha256',required=True)
    facet_contribution = subparsers.add_parser('continuation-facet-contribution-check',help='read-only prospective contribution validation; never admission, report completion or claim release')
    facet_contribution.add_argument('--delivery',type=Path,required=True)
    facet_contribution.add_argument('--delivery-sha256',required=True)
    facet_commit = subparsers.add_parser('continuation-facet-commit-check',help='offline replay of an existing explicit cross-run facet success; never dispatch or current process liveness proof')
    facet_commit.add_argument('--admission',type=Path,required=True)
    facet_commit.add_argument('--admission-sha256',required=True)
    facet_input = subparsers.add_parser('continuation-facet-input',help='literal paging of the original claimed handoff; not dispatch/admission authority')
    facet_input.add_argument('--current',type=Path,required=True)
    facet_input.add_argument('--current-sha256',required=True)
    facet_input.add_argument('--task',required=True)
    facet_input.add_argument('--claim-id',required=True)
    facet_input.add_argument('--offset',type=int,default=0)
    facet_input.add_argument('--limit',type=int,default=2048)
    facet_input.add_argument('--expect-input')
    stopped = subparsers.add_parser('continuation-stop-check',help='fresh read-only known-process observations; not all-writer proof or dispatch authority')
    subparsers.add_parser('runtime-info',help='print whitelisted owned child runtime metadata; no arbitrary environment or credentials')
    for option in ('plan','tasks','authority','output'):
        stopped.add_argument('--'+option,required=True,type=Path)
    decisions = subparsers.add_parser("decisions", help="record supplied answers without changing finding acceptance")
    decisions.add_argument("--validation", required=True)
    decisions.add_argument("--answers", help="filled decision input JSON; omission produces a bound template")
    decisions.add_argument("--output")
    authority = subparsers.add_parser("authority", help="read declared authoritative CSV/Markdown/XLSX lists from the target snapshot")
    authority.add_argument("--tasks", required=True)
    authority_input = authority.add_mutually_exclusive_group(required=True)
    authority_input.add_argument("--spec", help="declared authority selection/column configuration")
    authority_input.add_argument("--inventory", help="verify an existing inventory by rereading the original snapshot")
    authority.add_argument('--page',action='store_true',help='bounded complete-row projection of --inventory, not replacement authority')
    authority.add_argument('--offset',type=int,default=0)
    authority.add_argument('--limit',type=int,default=20)
    authority.add_argument('--expect-inventory',help='required inventory fingerprint for nonzero page offsets')
    authority.add_argument("--output")
    report = subparsers.add_parser("report", help="render a self-contained HTML report from validation JSON")
    report.add_argument("--validation", required=True)
    report.add_argument("--format", choices=("html", "markdown"), default="html")
    report.add_argument("--output")
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            repo = Path(args.repo)
            background = Path(args.background_file).read_text(encoding="utf-8") if args.background_file else ""
            brief = load_json(Path(args.review_brief)) if args.review_brief else None
            value = make_tasks(
                repo, args.from_ref, args.to_ref, args.scenario, background, args.vcs,
                args.max_files_per_task, args.max_source_lines_per_task, tuple(args.include), brief,
                args.include_unversioned, tuple(args.artifact + ([str(Path(args.background_file).resolve())] if args.background_file else [])), args.snapshot_dir,
                args.trace_scope, args.max_source_bytes_per_task,
                require_read_proof=not args.allow_unverified_reads,
            )
            write_output(json.dumps(value, ensure_ascii=False, indent=2) + "\n", args.output)
        elif args.command == "evidence":
            repo = Path(args.repo)
            check_evidence_output(args.output)
            if bool(args.filelist) == bool(args.files):
                raise ReviewError("provide exactly one of --filelist or one or more --file")
            arguments = {"project_root": str(repo.resolve())}
            if args.filelist:
                arguments["filelist"] = args.filelist
            else:
                arguments["files"] = args.files
            if args.tops:
                arguments["top_modules"] = args.tops
            value = mcp_evidence(repo, args.tool, arguments, args.startup_timeout, args.request_timeout, args.total_timeout,
                                 load_json(Path(args.tasks)) if args.tasks else None,args.filelist_root_env,args.filelist_prefix_env)
            write_evidence_output(json.dumps(value, ensure_ascii=False, indent=2) + "\n", args.output)
        elif args.command == "validate":
            manifest = load_json(Path(args.tasks))
            raw = load_json(Path(args.findings))
            findings = raw["findings"] if isinstance(raw, dict) and isinstance(raw.get("findings"), list) else raw
            if not isinstance(findings, list):
                raise ReviewError("findings JSON must be an array or {\"findings\": [...]}")
            documents = [load_json(Path(path)) for path in args.evidence]
            evidence_documents = {document.get("evidence_id"): document for document in documents if isinstance(document, dict) and isinstance(document.get("evidence_id"), str)}
            task_results = raw.get("task_results") if isinstance(raw, dict) else None
            if isinstance(raw, dict) and raw.get("format") in {"chip-review-task-result/v1", "chip-review-task-result/v2"}:
                task_results = [raw]
            if task_results is None and isinstance(raw, dict) and any(raw.get(key) for key in ("forward_risks", "assumptions", "questions", "traceability_observations")):
                raise ReviewError("前瞻观察须使用任务结果信封，请先 collect --tasks")
            if task_results is not None:
                # Reconstruct candidates from envelopes, not an editable aggregate.
                completion_ledger(manifest, task_results)
                findings = [{**item, "task_id": result.get("task_id")} for result in task_results if isinstance(result, dict) and isinstance(result.get("findings"), list) for item in result["findings"] if isinstance(item, dict)]
            value = validate_findings(manifest, findings, evidence_documents, task_results, load_json(Path(args.authority)) if args.authority else None, [load_json(Path(path)) for path in args.read_proof], args.require_read_proof)
            write_output(json.dumps(value, ensure_ascii=False, indent=2) + "\n", args.output)
        elif args.command == "collect":
            if (args.read_proof or args.require_read_proof) and not args.tasks:
                raise ReviewError("读取证明检查需要 --tasks")
            value = collect_findings([Path(path) for path in args.findings], load_json(Path(args.tasks)) if args.tasks else None, [load_json(Path(path)) for path in args.read_proof], args.require_read_proof)
            write_output(json.dumps(value, ensure_ascii=False, indent=2) + "\n", args.output)
        elif args.command == "status":
            manifest = load_json(Path(args.tasks))
            value = collect_findings([Path(path) for path in args.result], manifest, [load_json(Path(path)) for path in args.read_proof], args.require_read_proof)["completion"]
            write_output(json.dumps(value, ensure_ascii=False, indent=2) + "\n", args.output)
        elif args.command == "dispatch":
            from task_dispatch import build_dispatch, DispatchError
            manifest = load_json(Path(args.tasks))
            if not isinstance(manifest, dict) or manifest.get("format") != "chip-review-tasks/v2" or not isinstance(manifest.get("tasks"), list):
                raise ReviewError("dispatch 需要原始 v2 manifest；不能使用任务投影")
            ledger = collect_findings([Path(path) for path in args.result], manifest, [load_json(Path(path)) for path in args.read_proof], args.require_read_proof)["completion"]
            try:
                value = build_dispatch(manifest, ledger, fingerprint, args.task, args.offset, args.limit,
                                       args.expect_ledger, args.all_tasks, str(Path(args.tasks).resolve()))
            except DispatchError as exc:
                raise ReviewError(str(exc)) from exc
            serialized = json.dumps(value, ensure_ascii=False, indent=2) + "\n"
            write_output(serialized, args.output)
        elif args.command == "trace-dispatch":
            from trace_dispatch import build_trace_dispatch
            from traceability import TraceError
            try:
                documents = [load_json(Path(path)) for path in args.evidence]
                evidence_documents = {document.get("evidence_id"): document for document in documents if isinstance(document, dict) and isinstance(document.get("evidence_id"), str)}
                value = build_trace_dispatch(load_json(Path(args.tasks)), load_json(Path(args.authority)),
                    [load_json(Path(path)) for path in args.result], validate_findings, evidence_documents,
                    [load_json(Path(path)) for path in args.read_proof], args.require_read_proof,
                    args.offset, args.limit, args.expect_state, args.index_only,
                    load_json(Path(args.plan)) if args.plan else None, args.task)
            except (TraceError, OSError) as exc:
                raise ReviewError(str(exc)) from exc
            write_output(json.dumps(value, ensure_ascii=False, indent=2) + "\n", args.output)
        elif args.command == "trace-plan":
            from trace_assignment import make_plan, verify_plan
            from traceability import TraceError
            check_evidence_output(args.output)
            try:
                manifest, inventory = load_json(Path(args.tasks)), load_json(Path(args.authority))
                if args.plan:
                    value = verify_plan(manifest, inventory, load_json(Path(args.plan)), validate_findings)
                else:
                    value = make_plan(manifest, inventory, load_json(Path(args.spec)), validate_findings)
            except (TraceError, OSError) as exc:
                raise ReviewError(str(exc)) from exc
            write_evidence_output(json.dumps(value, ensure_ascii=False, indent=2) + "\n", args.output)
        elif args.command == "trace-coordinate":
            from trace_coordinate import coordinate
            from traceability import TraceError
            try:
                documents = [load_json(Path(path)) for path in args.evidence]
                evidence_documents = {document.get("evidence_id"): document for document in documents if isinstance(document, dict) and isinstance(document.get("evidence_id"), str)}
                value = coordinate(args.coord_dir, args.action, load_json(Path(args.tasks)), load_json(Path(args.authority)),
                    load_json(Path(args.plan)), validate_findings, task_id=args.task, claim_id=args.claim_id, reason=args.reason,
                    results=[load_json(Path(path)) for path in args.result], evidence=evidence_documents,
                    read_proofs=[load_json(Path(path)) for path in args.read_proof], require_read_proof=args.require_read_proof,
                    lock_timeout=args.lock_timeout)
            except (TraceError, OSError) as exc:
                raise ReviewError(str(exc)) from exc
            write_output(json.dumps(value, ensure_ascii=False, indent=2) + "\n", None)
        elif args.command == "source":
            from source_pages import source_page
            from task_dispatch import DispatchError
            manifest = load_json(Path(args.tasks))
            ledger = completion_ledger(manifest, [])
            try:
                value = source_page(manifest, ledger, fingerprint, args.task, args.path, args.offset, args.limit)
            except DispatchError as exc:
                raise ReviewError(str(exc)) from exc
            write_output(json.dumps(value, ensure_ascii=False, indent=2) + "\n", args.output)
        elif args.command == "read-proof":
            from read_proof import build_proof, ReadProofError
            try:
                value = build_proof(load_json(Path(args.tasks)), args.task, args.session_export, args.owner_agent)
            except (ReadProofError, OSError, KeyError, TypeError) as exc:
                raise ReviewError(str(exc)) from exc
            write_output(json.dumps(value, ensure_ascii=False, indent=2) + "\n", args.output)
        elif args.command == "import-run":
            from run_artifacts import import_junit, RunArtifactError
            try:
                value = import_junit(args.junit, args.id_map)
            except (RunArtifactError, OSError) as error:
                raise ReviewError(str(error)) from error
            write_output(json.dumps(value, ensure_ascii=False, indent=2) + "\n", args.output)
        elif args.command == "continuation-plan":
            import native_continuation_plan as continuation_plan
            import staged_receipt
            import native_delivery
            try:
                destination=args.output.absolute()
                staged_receipt.directory(destination.parent)
                if destination.exists() or destination.is_symlink():raise ValueError('Existing continuation evidence retained')
                if args.predecessor.absolute().resolve()!=args.predecessor.absolute():
                    raise ValueError('Canonical predecessor descriptor path required')
                manifest=load_json(args.tasks)
                if (destination.is_relative_to(args.predecessor.absolute().parent)
                        or destination.is_relative_to(Path(manifest['snapshot']['root']).resolve())):
                    raise ValueError('Continuation evidence must be outside predecessor namespace and frozen source')
                if args.verify_plan:
                    value=load_json(args.verify_plan)
                    if (value.get('predecessor')!=str(args.predecessor.absolute())
                            or value.get('predecessor_sha256')!=args.predecessor_sha256):
                        raise ValueError('Explicit predecessor differs from supplied plan')
                    continuation_plan.verify(value,args.tasks,args.authority)
                else:value=continuation_plan.build(args.predecessor,args.predecessor_sha256,args.tasks,args.authority)
                old_run=load_json(args.predecessor)
                old_library=old_run['staged_bridge_binding']['receipts']['delivery'].get('runtime_module_root')
                if old_library and destination.is_relative_to(Path(old_library).resolve().parent):
                    raise ValueError('Continuation evidence cannot be written into predecessor runtime')
                native_delivery.publish(destination,value)
            except (OSError,ValueError,KeyError,TypeError) as exc:
                raise ReviewError('接续计划核验失败（'+type(exc).__name__+'）；原运行保留且未授权派发。') from exc
        elif args.command == 'runtime-info':
            from native_runtime_io import info
            try:print(json.dumps(info(),ensure_ascii=False,indent=2))
            except (OSError,ValueError,KeyError,TypeError) as exc:
                raise ReviewError('运行子进程元数据核验失败（'+type(exc).__name__+'）；不输出环境或凭据。') from exc
        elif args.command == 'continuation-queue':
            import native_continuation_queue
            try:
                value=native_continuation_queue.build(args.current,args.current_sha256,owner=args.task,
                    offset=args.offset,limit=args.limit,expect_queue=args.expect_queue)
                print(json.dumps(value,ensure_ascii=False,indent=2))
            except (OSError,ValueError,KeyError,TypeError) as exc:
                raise ReviewError('接续待办核验失败（'+type(exc).__name__+'）；不授权派发或释放旧占用。') from exc
        elif args.command == 'continuation-facet-handoff':
            import native_continuation_facet
            try:
                value=native_continuation_facet.build(args.current,args.current_sha256,
                    args.assignment,args.assignment_sha256,args.task)
                print(json.dumps(value,ensure_ascii=False,indent=2))
            except (OSError,ValueError,KeyError,TypeError) as exc:
                raise ReviewError('方面交接核验失败（'+type(exc).__name__+'）；不授权新会话派发或释放旧占用。') from exc
        elif args.command == 'continuation-facet-preconditions':
            from native_continuation_facet_claim import audit_current
            try:
                value=audit_current(args.current,args.current_sha256,args.task,args.claim_id)
                print(json.dumps(value,ensure_ascii=False,indent=2))
            except (OSError,ValueError,KeyError,TypeError) as exc:
                raise ReviewError('方面前置核验失败（'+type(exc).__name__+'）；不授权派发、恢复或报告完成。') from exc
        elif args.command == 'continuation-facet-input':
            from native_continuation_facet_input import page_current
            try:
                value=page_current(args.current,args.current_sha256,args.task,args.claim_id,args.offset,args.limit,args.expect_input)
                print(json.dumps(value,ensure_ascii=False,indent=2))
            except (OSError,ValueError,KeyError,TypeError) as exc:
                raise ReviewError('交接分页失败（'+type(exc).__name__+'）；不提供部分输入完成或派发许可。') from exc
        elif args.command == 'continuation-facet-commit-check':
            from native_continuation_facet_commit import verify_current
            try:
                print(json.dumps(verify_current(args.admission,args.admission_sha256),ensure_ascii=False,indent=2))
            except (OSError,ValueError,KeyError,TypeError) as exc:
                raise ReviewError('跨轮专项提交核验失败（'+type(exc).__name__+'）；不修复记录或授予派发许可。') from exc
        elif args.command == 'continuation-facet-contribution-check':
            from native_continuation_facet_contribution import evaluate
            try:
                value=evaluate(args.delivery,args.delivery_sha256)
                print(json.dumps(value,ensure_ascii=False,indent=2))
                return 0 if value['status']=='ready' else 2
            except (OSError,ValueError,KeyError,TypeError) as exc:
                raise ReviewError('方面贡献核验失败（'+type(exc).__name__+'）；不准入审查结果、生成完成报告或释放占用。') from exc
        elif args.command == 'continuation-facet-delivery-check':
            from native_continuation_facet_delivery import verify_current
            try:
                value=verify_current(args.delivery,args.delivery_sha256)
                print(json.dumps(value,ensure_ascii=False,indent=2))
                if value['status']!='captured':return 2
            except (OSError,ValueError,KeyError,TypeError) as exc:
                raise ReviewError('方面交付核验失败（'+type(exc).__name__+'）；不准入审查结果或释放占用。') from exc
        elif args.command == 'continuation-stop-check':
            import native_process_observation as process_observation
            import native_delivery
            import staged_receipt
            try:
                destination=args.output.absolute();staged_receipt.directory(destination.parent)
                if destination.exists() or destination.is_symlink():raise ValueError('Existing observation retained')
                plan=load_json(args.plan);manifest=load_json(args.tasks)
                predecessor=Path(plan['predecessor'])
                if not predecessor.is_absolute() or predecessor.resolve()!=predecessor:
                    raise ValueError('Canonical predecessor required')
                old=load_json(predecessor)
                library=old['staged_bridge_binding']['receipts']['delivery']['runtime_module_root']
                if any(destination.is_relative_to(path) for path in (
                        predecessor.parent,Path(manifest['snapshot']['root']).resolve(),
                        Path(library).resolve().parent,Path(__file__).resolve().parent.parent)):
                    raise ValueError('Observation output must remain outside runtime, source and predecessor')
                value=process_observation.observe(plan,args.tasks,args.authority)
                native_delivery.publish(destination,value)
                if value['status']!='observed':return 3
            except (OSError,ValueError,KeyError,TypeError) as exc:
                raise ReviewError('旧宿主实时检查失败（'+type(exc).__name__+'）；不释放 claim 或授权派发。') from exc
        elif args.command == 'continuation-gate':
            import native_continuation_gate
            import native_delivery
            import staged_receipt
            try:
                destination=args.output.absolute()
                staged_receipt.directory(destination.parent)
                if destination.exists() or destination.is_symlink():raise ValueError('Existing evidence retained')
                plan=load_json(args.plan);manifest=load_json(args.tasks)
                for descriptor in (Path(plan['predecessor']),args.current.absolute()):
                    if descriptor.resolve()!=descriptor:raise ValueError('Canonical descriptor required')
                    if destination.is_relative_to(descriptor.parent):raise ValueError('Output cannot mutate an attempt namespace')
                    run=load_json(descriptor)
                    library=run['staged_bridge_binding']['receipts']['delivery']['runtime_module_root']
                    if destination.is_relative_to(Path(library).resolve().parent):raise ValueError('Output cannot mutate runtime')
                if destination.is_relative_to(Path(manifest['snapshot']['root']).resolve()):
                    raise ValueError('Output cannot mutate frozen snapshot')
                value=native_continuation_gate.build(plan,args.tasks,args.authority,args.current,args.current_sha256)
                native_delivery.publish(destination,value)
            except (OSError,ValueError,KeyError,TypeError) as exc:
                raise ReviewError('跨轮来源核验失败（'+type(exc).__name__+'）；不授权派发或释放旧占用。') from exc
        elif args.command in {"quality-template", "quality-assess"}:
            from quality_assessment import template, assess, workbench, QualityError
            from review_snapshot import SnapshotError
            try:
                if args.output and Path(args.output).exists():
                    raise QualityError("输出已存在；保留原人工记录，请选择新路径")
                manifest, validation = load_json(Path(args.tasks)), load_json(Path(args.validation))
                if args.command == "quality-assess":
                    value = assess(manifest, validation, load_json(Path(args.labels)))
                else:
                    value = workbench(manifest, validation) if args.format == "html" else template(manifest, validation)
                write_output(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2) + "\n", args.output)
            except (QualityError, SnapshotError, OSError, KeyError, TypeError, ValueError) as exc:
                raise ReviewError(str(exc)) from exc
        elif args.command == "decisions":
            from forward_review import decision_template, attach_decisions
            validation = load_json(Path(args.validation))
            try:
                value = attach_decisions(validation, load_json(Path(args.answers)), fingerprint, chinese_prose_error) if args.answers else decision_template(validation, fingerprint)
            except (ValueError, KeyError) as exc:
                raise ReviewError(str(exc)) from exc
            write_output(json.dumps(value, ensure_ascii=False, indent=2) + "\n", args.output)
        elif args.command == "authority":
            from traceability import authority_inventory, verify_inventory, TraceError
            try:
                manifest = load_json(Path(args.tasks))
                if args.page and not args.inventory:
                    raise TraceError('--page 需要已生成的 --inventory')
                if not args.page and (args.offset!=0 or args.limit!=20 or args.expect_inventory is not None):
                    raise TraceError('分页参数只能与 --page 使用')
                if args.inventory:
                    value = load_json(Path(args.inventory))
                    if args.page:
                        from authority_pages import authority_page
                        value=authority_page(manifest,value,args.offset,args.limit,args.expect_inventory)
                    else:
                        verify_inventory(manifest, value)
                        value = {"format": "chip-review-authority-check/v1", "status": "consistent",
                             "inventory_fingerprint": value["fingerprint"], "counts": value["counts"],
                             "policy": "consistency-only-not-implementation-or-coverage"}
                else:
                    value = authority_inventory(manifest, load_json(Path(args.spec)))
            except (TraceError, OSError) as exc:
                raise ReviewError(str(exc)) from exc
            write_output(json.dumps(value, ensure_ascii=False, indent=2) + "\n", args.output)
        else:
            validation = load_json(Path(args.validation))
            value = html_report(validation) if args.format == "html" else markdown_report(validation)
            write_output(value, args.output)
    except ReviewError as exc:
        print(f"chip-review: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
