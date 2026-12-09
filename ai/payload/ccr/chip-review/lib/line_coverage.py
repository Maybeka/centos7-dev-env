"""Read bounded LCOV line counters without conflating hits with functional coverage."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath
import re

MAX_BYTES = 16 * 1024 * 1024
MAX_POINTS = 250_000
META = {"VER", "FN", "FNDA", "FNL", "FNA", "FNF", "FNH", "BRDA", "BRF", "BRH", "MCDC", "MCF", "MCH", "LF", "LH"}


class CoverageError(ValueError):
    pass


def parse_lcov(data: bytes) -> dict[str, dict[int, int]]:
    if len(data) > MAX_BYTES:
        raise CoverageError("LCOV 制品超过字节上限")
    records = {}
    current = None
    named = False
    point_count = 0
    for number, row in enumerate(data.decode("utf-8").splitlines(), 1):
        if not row.strip() or row.startswith("#"):
            continue
        key, _, value = row.partition(":")
        if key == "TN" and current is None and not named:
            named = True
        elif key == "SF" and current is None and value.strip() and value not in records:
            current = value
            records[current] = {}
        elif row == "end_of_record" and current is not None:
            current = None
            named = False
        elif key == "DA" and current is not None:
            match = re.fullmatch(r"([1-9][0-9]{0,8}),([0-9]{1,18})(?:,[^,\s]+)?", value)
            if not match or int(match[1]) in records[current] or point_count >= MAX_POINTS:
                raise CoverageError(f"LCOV 第 {number} 行的计数非法、重复或超过上限")
            records[current][int(match[1])] = int(match[2])
            point_count += 1
        elif current is not None and key in META and ":" in row:
            # Branch/function data and summary counters are deliberately not evidence of line hits.
            continue
        else:
            raise CoverageError(f"LCOV 第 {number} 行的记录不受支持或重复；多个同文件记录需由覆盖工具先汇总")
    if current is not None or named or not point_count:
        raise CoverageError("LCOV 记录未闭合或没有行计数")
    return records


def bind_lcov(metadata: bytes, read_captured, source_files, revision, configuration, working_inputs):
    """Return only counters whose source was explicitly mapped to byte-identical reviewed input."""
    value = json.loads(metadata)
    if not isinstance(value, dict) or value.get("format") != "chip-review-lcov-line/v1":
        raise CoverageError("覆盖制品声明须使用 chip-review-lcov-line/v1")
    if value.get("run_revision") != revision or value.get("run_configuration") != configuration:
        raise CoverageError("覆盖制品自身的版本或配置与本次审查不一致")
    if revision == "WORKING" and value.get("run_input_sha256") != working_inputs:
        raise CoverageError("WORKING 覆盖制品的输入指纹不一致")
    trace = value.get("tracefile")
    if not isinstance(trace, dict) or not isinstance(trace.get("path"), str) or not trace["path"].strip():
        raise CoverageError("覆盖制品声明缺少捕获的原始 LCOV 路径")
    raw = read_captured(trace["path"])
    if hashlib.sha256(raw).hexdigest() != trace.get("sha256"):
        raise CoverageError("原始 LCOV 内容指纹不一致")
    parsed = parse_lcov(raw)
    sources = value.get("sources")
    if not isinstance(sources, list) or not sources:
        raise CoverageError("覆盖制品须显式映射 LCOV 源路径及运行时源码 SHA-256")
    points, seen = {}, set()
    for source in sources:
        if not isinstance(source, dict) or any(not isinstance(source.get(key), str) for key in ("lcov_path", "path", "sha256")):
            raise CoverageError("LCOV 源路径映射无效")
        name, path = source["lcov_path"], source["path"]
        source_info = source_files.get(path)
        if name not in parsed or name in seen or path in points or not source_info or \
                PurePosixPath(path).is_absolute() or ".." in PurePosixPath(path).parts or source_info["sha256"] != source["sha256"]:
            raise CoverageError(f"LCOV 映射不唯一、源文件不在审查范围或 SHA-256 不匹配：{path}")
        count = source_info.get("line_count")
        if type(count) is not int or any(line > count for line in parsed[name]):
            raise CoverageError(f"LCOV 行号超出冻结源码：{path}")
        seen.add(name)
        points[path] = parsed[name]
    if not any(points.values()):
        raise CoverageError("所声明的范围没有可绑定的 LCOV 行计数")
    return points, {"tracefile": trace["path"], "files": len(points), "unmapped_files": len(parsed) - len(seen),
                    "measured_lines": sum(map(len, points.values())),
                    "hit_lines": sum(hits > 0 for values in points.values() for hits in values.values())}


def read_captured_bytes(snapshot, path: str) -> bytes:
    key = Path(path)
    if key.is_absolute():
        key = key.resolve()
        if key.is_relative_to(snapshot["repository"]):
            key = key.relative_to(snapshot["repository"])
    name = key.as_posix()
    entry = snapshot.get("materials", {}).get(name) or snapshot["files"].get(name)
    if not entry:
        raise CoverageError(f"覆盖制品未捕获：{name}")
    stored = Path(snapshot["storage"]) / entry["stored_path"] if "stored_path" in entry else Path(snapshot["root"]) / name
    with stored.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) != entry["size"] or len(data) > MAX_BYTES or hashlib.sha256(data).hexdigest() != entry["sha256"]:
        raise CoverageError(f"覆盖制品超限或已更改：{name}")
    return data
