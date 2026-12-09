"""Snapshot-bound authoritative lists; no filename/text-match coverage inference.

XLSX reads SpreadsheetML literals, not a calculation engine. See Microsoft's
Open XML 'Retrieve cell values' and 'Working with formulas' documentation.
The offline runtime needs only Python 3.12's standard library.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import posixpath
from pathlib import Path, PurePosixPath
import re
import xml.etree.ElementTree as ET
import zipfile

from review_snapshot import canonical_hash, verify, SnapshotError

MAX_INPUT = 64 * 1024 * 1024
MAX_MEMBER = 32 * 1024 * 1024
MAX_EXPANDED = 128 * 1024 * 1024
MAX_ROWS = 100_000
MAX_TEXT = 1024 * 1024
NS = {"http://schemas.openxmlformats.org/spreadsheetml/2006/main", "http://purl.oclc.org/ooxml/spreadsheetml/main"}


class TraceError(ValueError):
    pass


def local(tag):
    return tag.rsplit("}", 1)[-1]


def children(node, name):
    return [item for item in node if local(item.tag) == name]


def scalar(value, cell, datatype="text", formula=None):
    if len(value) > MAX_TEXT:
        raise TraceError(f"单元格过长：{cell}")
    item = {"value": value, "cell": cell, "datatype": datatype}
    if formula is not None:
        item.update(formula=formula, cache_policy="not-recalculated-not-evidence")
    return item


def xml(data):
    upper = data.replace(b"\x00", b"").upper()
    if b"<!DOCTYPE" in upper or b"<!ENTITY" in upper:
        raise TraceError("XLSX XML 不允许 DTD/entity")
    try:
        return ET.fromstring(data)
    except ET.ParseError as exc:
        raise TraceError(f"无效 XLSX XML：{exc}") from exc


def address(value):
    match = re.fullmatch(r"([A-Z]{1,3})([1-9][0-9]*)", value or "")
    if not match:
        raise TraceError(f"无效 XLSX 单元格地址：{value}")
    column = 0
    for char in match[1]:
        column = column * 26 + ord(char) - 64
    row = int(match[2])
    if column > 16384 or row > 1048576:
        raise TraceError(f"XLSX 地址超出工作表边界：{value}")
    return column - 1, row


def rich_text(node):
    # Do not accidentally include phonetic rPh text in an identifier.
    return "".join(item.text or "" for child in node
                   for item in ([child] if local(child.tag) == "t" else children(child, "t") if local(child.tag) == "r" else []))


def xlsx_rows(data, spec):
    try:
        book = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise TraceError("文件不是可读 XLSX ZIP；旧 .xls/加密文件不支持") from exc
    with book:
        entries = book.infolist()
        names = [entry.filename for entry in entries]
        if len(names) != len(set(names)) or len(entries) > 20_000:
            raise TraceError("XLSX 包含重复或过多 ZIP 部件")
        if any(PurePosixPath(name).is_absolute() or ".." in PurePosixPath(name).parts or "\\" in name for name in names):
            raise TraceError("XLSX ZIP 部件路径不安全")
        if sum(entry.file_size for entry in entries) > MAX_EXPANDED or any(entry.file_size > MAX_MEMBER for entry in entries):
            raise TraceError("XLSX 解压尺寸超出明确读取上限")
        def part(name):
            if name not in names:
                raise TraceError(f"XLSX 缺少部件：{name}")
            try:
                return xml(book.read(name))
            except (RuntimeError, zipfile.BadZipFile, NotImplementedError) as exc:
                raise TraceError(f"XLSX 部件不可读：{name}") from exc
        workbook = part("xl/workbook.xml")
        if workbook.tag.removesuffix("workbook").rstrip("}").lstrip("{") not in NS:
            raise TraceError("未支持的 SpreadsheetML namespace")
        sheets = [node for node in workbook.iter() if local(node.tag) == "sheet"]
        sheet_name = spec.get("sheet")
        if sheet_name is None:
            if len(sheets) != 1:
                raise TraceError("多工作表 XLSX 必须显式指定 sheet；不默认选择第一张")
            sheet_name = sheets[0].get("name")
        selected = [node for node in sheets if node.get("name") == sheet_name]
        if len(selected) != 1:
            raise TraceError(f"找不到唯一工作表：{sheet_name}")
        relationship = next((value for key, value in selected[0].attrib.items() if local(key) == "id"), None)
        rels = [node for node in part("xl/_rels/workbook.xml.rels") if node.get("Id") == relationship]
        if len(rels) != 1 or rels[0].get("TargetMode") == "External" or not rels[0].get("Type", "").endswith("/worksheet"):
            raise TraceError("工作表 relationship 无效或指向外部输入")
        target = rels[0].get("Target", "")
        sheet_path = posixpath.normpath(target.lstrip("/") if target.startswith("/") else posixpath.join("xl", target))
        if not sheet_path.startswith("xl/") or "\\" in target:
            raise TraceError("工作表 relationship 越出 XLSX 部件范围")
        strings = []
        if "xl/sharedStrings.xml" in names:
            strings = [rich_text(node) for node in part("xl/sharedStrings.xml") if local(node.tag) == "si"]
        worksheet = part(sheet_path)
        sheet_data = children(worksheet, "sheetData")
        if len(sheet_data) != 1:
            raise TraceError("XLSX 工作表缺少唯一 sheetData")
        rows = []
        seen_rows = set()
        for row in children(sheet_data[0], "row"):
            try:
                number = int(row.get("r", "0"))
            except ValueError as exc:
                raise TraceError("XLSX row 缺少有效 r") from exc
            if not 1 <= number <= 1048576 or number in seen_rows:
                raise TraceError("XLSX 存在无效或重复 row")
            seen_rows.add(number)
            values = {}
            for node in children(row, "c"):
                locator = node.get("r")
                column, cell_row = address(locator)
                if cell_row != number or column in values:
                    raise TraceError(f"单元格行不一致或重复：{locator}")
                datatype = node.get("t", "n")
                v = children(node, "v")
                value = v[0].text or "" if v else ""
                f = children(node, "f")
                formula = f[0].text or "" if f else None
                if datatype == "s":
                    try:
                        if not value.isdigit():
                            raise ValueError()
                        value = strings[int(value)]
                    except (IndexError, ValueError) as exc:
                        raise TraceError(f"无效 shared string：{locator}") from exc
                    datatype = "text"
                elif datatype == "inlineStr":
                    inline = children(node, "is")
                    value = rich_text(inline[0]) if inline else ""
                    datatype = "text"
                elif datatype == "str":
                    datatype = "text"
                values[column] = scalar(value, locator, datatype, formula)
            rows.append((number, values))
            if len(rows) > MAX_ROWS:
                raise TraceError("XLSX 实际行数超过读取上限；不截断权威清单")
        merges = []
        for node in worksheet.iter():
            if local(node.tag) == "mergeCell":
                ref = node.get("ref", "")
                ends = ref.split(":")
                if len(ends) != 2:
                    raise TraceError("无法解释 merged cell 范围")
                start, end = address(ends[0]), address(ends[1])
                if start[0] > end[0] or start[1] > end[1]:
                    raise TraceError("merged cell 范围方向不合法")
                merges.append((start, end))
        return sorted(rows), {"sheet": sheet_name, "merges": merges}


def markdown_cells(line):
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    trailing_slashes = len(line[:-1]) - len(line[:-1].rstrip("\\")) if line.endswith("|") else 0
    if line.endswith("|") and trailing_slashes % 2 == 0:
        line = line[:-1]
    values, current = [], ""
    index = 0
    while index < len(line):
        char = line[index]
        if char == "\\" and index + 1 < len(line) and line[index + 1] in "|\\":
            index += 1
            current += line[index]
        elif char == "|":
            values.append(current.strip())
            current = ""
        else:
            current += char
        index += 1
    return [*values, current.strip()]


def text_rows(data, extension, spec):
    try:
        content = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise TraceError("CSV/Markdown 必须为 UTF-8；不能猜测或有损转换权威 ID") from exc
    if extension == ".csv":
        rows = []
        reader = csv.reader(io.StringIO(content, newline=""), strict=True)
        try:
            while True:
                start = reader.line_num + 1
                values = next(reader)
                rows.append((start, {column: scalar(value, f"line:{start}/column:{column + 1}") for column, value in enumerate(values)}))
                if len(rows) > MAX_ROWS:
                    raise TraceError("CSV 行数超过读取上限；不截断清单")
        except StopIteration:
            pass
        except csv.Error as exc:
            raise TraceError(f"无效 CSV：{exc}") from exc
        return rows, {}
    lines = content.splitlines()
    fenced = set()
    fence = None
    for index, line in enumerate(lines):
        mark = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
        if fence:
            fenced.add(index)
            if mark and mark[1][0] == fence[0] and len(mark[1]) >= len(fence) and not line[mark.end():].strip():
                fence = None
        elif mark:
            fenced.add(index)
            fence = mark[1]
    tables = []
    for index in range(len(lines) - 1):
        if "|" not in lines[index] or index in fenced or index + 1 in fenced:
            continue
        divider = markdown_cells(lines[index + 1])
        if not divider or not all(re.fullmatch(r":?-{3,}:?", cell) for cell in divider):
            continue
        table = [(index + 1, markdown_cells(lines[index]))]
        for next_index in range(index + 2, len(lines)):
            if not lines[next_index].strip() or "|" not in lines[next_index] or next_index in fenced:
                break
            table.append((next_index + 1, markdown_cells(lines[next_index])))
        tables.append(table)
    choice = spec.get("table_index")
    if choice is None:
        if len(tables) != 1:
            raise TraceError("Markdown 必须有唯一表格，或显式指定 table_index（从 1 开始）")
        choice = 1
    if type(choice) is not int or not 1 <= choice <= len(tables):
        raise TraceError("table_index 不存在")
    table = tables[choice - 1]
    if len(table) > MAX_ROWS:
        raise TraceError("Markdown 表格超过读取上限")
    width = len(table[0][1])
    if any(len(values) != width for _, values in table):
        raise TraceError("Markdown 表格列数不一致；请转义单元格中的 |")
    return [(line, {column: scalar(value, f"line:{line}/column:{column + 1}") for column, value in enumerate(values)}) for line, values in table], {"table_index": choice}


def read_list(data, spec):
    if spec.get("id_policy", "text") not in ("text", "raw_numeric", "source_locator"):
        raise TraceError("id_policy 必须是 text、显式 raw_numeric 或 row_mapping 的 source_locator")
    extension = Path(spec["path"]).suffix.lower()
    if len(data) > MAX_INPUT:
        raise TraceError("权威文件超过 64 MiB 读取上限；不截断清单")
    if extension not in {".csv", ".md", ".xlsx"}:
        raise TraceError("权威清单支持 CSV、Markdown 表格和 XLSX；旧 XLS/PDF 需先提供可追溯转换")
    rows, context = xlsx_rows(data, spec) if extension == ".xlsx" else text_rows(data, extension, spec)
    if "row_mapping" in spec:
        from authority_mapping import mapped_list
        return mapped_list(data, rows, context, spec)
    if spec.get("id_policy") == "source_locator":
        raise TraceError("source_locator 需要完整 row_mapping，不能自动忽略章节或缺 ID 的行")
    header_row = spec.get("header_row", rows[0][0] if rows else 1)
    if type(header_row) is not int or header_row < 1:
        raise TraceError("header_row 必须是实际正整数行号")
    header = next((values for number, values in rows if number == header_row), None)
    if header is None:
        raise TraceError("header_row 不存在")
    labels = {column: cell["value"].strip() for column, cell in header.items()}
    columns = {}
    for field, default in (("id_column", "ID"), ("title_column", "Title")):
        label = spec.get(field, default)
        matches = [column for column, text in labels.items() if text == label]
        if not isinstance(label, str) or not label or len(matches) != 1:
            raise TraceError(f"{field} 必须定位唯一表头：{label}")
        columns[field] = matches[0]
        if "formula" in header[matches[0]]:
            raise TraceError("权威列名不能来自公式缓存")
    if columns["id_column"] == columns["title_column"]:
        raise TraceError("ID 和描述必须为不同列")
    items = []
    seen = set()
    for number, values in rows:
        if number <= header_row or not any(cell["value"].strip() or "formula" in cell for cell in values.values()):
            continue
        selected = [values.get(columns[field], scalar("", f"row:{number}")) for field in ("id_column", "title_column")]
        for cell in selected:
            if "formula" in cell:
                raise TraceError(f"权威 ID/描述不能使用未重算公式缓存：{cell['cell']}")
            if cell["datatype"] != "text" and not (spec.get("id_policy") == "raw_numeric" and cell is selected[0] and cell["datatype"] == "n"):
                raise TraceError(f"权威 ID/描述必须为文本以保留前导零与格式：{cell['cell']}")
            if not cell["value"].strip():
                raise TraceError(f"权威清单非空行缺少 ID/描述：{number}")
        for (start_col, start_row), (end_col, end_row) in context.get("merges", []):
            if start_row <= number <= end_row and any(start_col <= col <= end_col for col in columns.values()):
                raise TraceError(f"权威 ID/描述位于合并单元格，不能猜测向下填充：{number}")
        identity, title = (cell["value"].strip() for cell in selected)
        if identity in seen:
            raise TraceError(f"权威清单重复 ID：{identity}")
        seen.add(identity)
        items.append({"id": identity, "title": title, "row": number, "id_cell": selected[0]["cell"], "title_cell": selected[1]["cell"],
                      "fields": [{"column": column + 1, "header": labels.get(column, ""), **cell} for column, cell in sorted(values.items())]})
    if not items:
        raise TraceError("权威清单没有条目，不能声明完成全量追溯")
    return items, {key: value for key, value in context.items() if key != "merges"}


def authority_inventory(manifest, spec):
    if not isinstance(spec, dict) or spec.get("format") != "chip-review-authority-spec/v1" or not isinstance(spec.get("lists"), list) or not spec["lists"]:
        raise TraceError("spec 必须是 chip-review-authority-spec/v1 且 lists 非空")
    if manifest.get("fingerprint") != canonical_hash({key: value for key, value in manifest.items() if key != "fingerprint"}):
        raise TraceError("任务 manifest fingerprint 不匹配")
    snapshot = manifest.get("snapshot")
    if not snapshot:
        raise TraceError("权威清单必须绑定 prepare 快照")
    try:
        verify(snapshot)
    except (SnapshotError, OSError) as exc:
        raise TraceError(str(exc)) from exc
    if snapshot["repository"] != manifest.get("repository") or snapshot["vcs"] != manifest.get("vcs") or snapshot["revision"] != manifest.get("resolved_target"):
        raise TraceError("权威清单 snapshot 与任务的项目/目标版本不一致")
    lists, identities = [], set()
    for config in spec["lists"]:
        if not isinstance(config, dict) or config.get("kind") not in ("feature", "testcase") or not isinstance(config.get("path"), str):
            raise TraceError("lists 条目须包含 feature/testcase kind 和 path")
        name = config["path"]
        if Path(name).is_absolute():
            original = Path(name).resolve()
            name = original.relative_to(snapshot["repository"]).as_posix() if original.is_relative_to(Path(snapshot["repository"])) else str(original)
        if config.get("version") is not None and (not isinstance(config["version"], str) or not config["version"].strip()):
            raise TraceError("权威清单 version 是可选的非空声明文本；实际内容版本始终绑定 sha256")
        entry = snapshot.get("materials", {}).get(name) or snapshot["files"].get(name)
        if not entry:
            raise TraceError(f"权威文件未被捕获到快照：{name}；外部文件需 prepare --artifact")
        stored = Path(snapshot["storage"]) / entry["stored_path"] if "stored_path" in entry else Path(snapshot["root"]) / name
        data = stored.read_bytes()
        if hashlib.sha256(data).hexdigest() != entry["sha256"]:
            raise TraceError("权威文件在读取期间发生变化")
        items, context = read_list(data, config)
        for item in items:
            identity = (config["kind"], item["id"])
            if identity in identities:
                raise TraceError(f"同类权威清单跨文件重复 ID：{identity}")
            identities.add(identity)
        lists.append({"kind": config["kind"], "path": name, "sha256": entry["sha256"], "content_version": f"sha256:{entry['sha256']}",
                      "content_origin": "captured-artifact" if "stored_path" in entry else "target-version",
                      "declared_version": config.get("version"), "context": context, "items": items})
    value = {"format": "chip-review-authority-inventory/v1", "manifest_fingerprint": manifest["fingerprint"],
             "snapshot_id": snapshot["snapshot_id"], "spec": spec, "lists": lists,
             "counts": {kind: sum(len(group["items"]) for group in lists if group["kind"] == kind) for kind in ("feature", "testcase")},
             "policy": "authority-selection-is-declared; inventory-does-not-prove-implementation-or-coverage"}
    value["fingerprint"] = canonical_hash(value)
    return value


def verify_inventory(manifest, inventory):
    if not isinstance(inventory, dict) or inventory.get("format") != "chip-review-authority-inventory/v1":
        raise TraceError("不是权威清单 inventory")
    if inventory.get("fingerprint") != canonical_hash({key: value for key, value in inventory.items() if key != "fingerprint"}):
        raise TraceError("权威清单 inventory fingerprint 不匹配")
    actual = authority_inventory(manifest, inventory.get("spec"))
    if actual != inventory:
        raise TraceError("权威清单库存与本次快照重新读取结果不一致；不能遗漏或改写条目")


FACETS = ("implementation", "testcase", "regression", "checker", "coverage", "execution")
DEFAULT_REQUIRED = {"feature": list(FACETS[:5]), "testcase": ["implementation", "regression", "checker", "coverage"]}


def captured_run_name(snapshot, name):
    original = Path(name)
    if original.is_absolute():
        original = original.resolve()
        name = original.relative_to(snapshot["repository"]).as_posix() if original.is_relative_to(snapshot["repository"]) else str(original)
    return name


def load_run_states(snapshot, name, revision, configuration, working_inputs):
    """Read and bind a captured run once, before matching any authority IDs."""
    name = captured_run_name(snapshot, name)
    entry = snapshot.get("materials", {}).get(name) or snapshot["files"].get(name)
    if entry is None:
        raise TraceError("运行结果未捕获")
    stored = Path(snapshot["storage"]) / entry["stored_path"] if "stored_path" in entry else Path(snapshot["root"]) / name
    try:
        if entry["size"] > MAX_INPUT:
            raise TraceError("机器可读运行结果超过读取上限")
        data = stored.read_bytes()
        if hashlib.sha256(data).hexdigest() != entry["sha256"]:
            raise TraceError("运行制品在读取期间改变")
        value = json.loads(data)
    except TraceError:
        raise
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        raise TraceError("运行结论须使用机器可读结果 JSON；原始日志不能仅凭模型概述升级为通过") from exc
    if not isinstance(value, dict) or value.get("format") != "chip-review-run-result/v1":
        raise TraceError("运行结果需要 chip-review-run-result/v1 格式，不能把无关 JSON 当作回归记录")
    if "adapter" in value:
        from run_artifacts import verify_adapter, bounded_read, RunArtifactError
        def captured_raw(path):
            original = Path(path)
            key = str(original)
            if original.is_absolute():
                original = original.resolve()
                key = original.relative_to(snapshot["repository"]).as_posix() if original.is_relative_to(snapshot["repository"]) else str(original)
            entry = snapshot.get("materials", {}).get(key) or snapshot["files"].get(key)
            if entry is None:
                raise RunArtifactError("转换来源的原始 JUnit/ID 映射未捕获")
            stored = Path(snapshot["storage"]) / entry["stored_path"] if "stored_path" in entry else Path(snapshot["root"]) / key
            data = bounded_read(stored)
            if hashlib.sha256(data).hexdigest() != entry["sha256"]:
                raise RunArtifactError("转换来源的原始制品在读取期间改变")
            return data
        try:
            verify_adapter(value, captured_raw)
        except (RunArtifactError, OSError, ValueError) as error:
            raise TraceError(f"运行转换来源校验失败：{error}") from error
    if value.get("run_revision") != revision or value.get("run_configuration") != configuration:
        raise TraceError("运行制品自身的版本/配置与本次目标不一致")
    if revision == "WORKING" and value.get("run_input_sha256") != working_inputs:
        raise TraceError("WORKING 运行制品自身的输入内容版本不一致")
    cases = value.get("testcases")
    if not isinstance(cases, list) or len(cases) > MAX_ROWS or any(not isinstance(case, dict) or not isinstance(case.get("id"), str) or not case["id"].strip() or case.get("state") not in ("passed", "failed", "not_run") for case in cases):
        raise TraceError("运行结果 testcase 记录不合法或超过条目上限")
    states = {case["id"]: case["state"] for case in cases}
    if len(states) != len(cases):
        raise TraceError("运行制品存在重复 testcase 结果")
    return states


def run_result_error(snapshot, proof, revision, configuration, testcase_id, state, working_inputs):
    try:
        states = load_run_states(snapshot, proof["path"], revision, configuration, working_inputs)
    except TraceError as exc:
        return str(exc)
    if states.get(testcase_id) != state:
        return "执行观察与运行制品中的 testcase ID/结果不一致"
    return None


def matrix_policy(spec):
    required = spec.get("required_facets", DEFAULT_REQUIRED)
    if not isinstance(required, dict) or set(required) != {"feature", "testcase"}:
        raise TraceError("required_facets 须明确 feature 和 testcase 的静态闭环要求")
    for kind, fields in required.items():
        if not isinstance(fields, list) or not fields or any(not isinstance(field, str) or field not in FACETS[:-1] for field in fields) or len(fields) != len(set(fields)) or "implementation" not in fields:
            raise TraceError(f"{kind} required_facets 须含 implementation，不能重复或含未知字段")
    require_execution = spec.get("require_execution", False)
    if type(require_execution) is not bool:
        raise TraceError("require_execution 必须为布尔值")
    configuration = spec.get("expected_run_configuration")
    if configuration is not None and (not isinstance(configuration, str) or not configuration.strip()):
        raise TraceError("expected_run_configuration 必须为非空配置标识文本")
    artifacts = spec.get("execution_artifacts", [])
    if not isinstance(artifacts, list) or len(artifacts) > 64 or any(not isinstance(path, str) or not path.strip() for path in artifacts):
        raise TraceError("execution_artifacts 须为至多 64 个非空制品路径")
    if artifacts and (configuration is None or len(set(artifacts)) != len(artifacts)):
        raise TraceError("execution_artifacts 需要明确配置且不允许重复路径")
    coverage = spec.get("line_coverage_artifacts", [])
    if not isinstance(coverage, list) or len(coverage) > 16 or any(not isinstance(path, str) or not path.strip() for path in coverage):
        raise TraceError("line_coverage_artifacts 须为至多 16 个非空制品声明路径")
    if coverage and (configuration is None or len(set(coverage)) != len(coverage)):
        raise TraceError("line_coverage_artifacts 需要明确配置且不允许重复路径")
    return {"required_facets": required, "require_execution": require_execution, "expected_run_configuration": configuration,
            **({"execution_artifacts": artifacts} if artifacts else {}),
            **({"line_coverage_artifacts": coverage} if coverage else {})}


def validate_matrix(manifest, inventory, results, ledger, prose_error, compiler_check=None):
    """Reduce local, evidence-backed observations; don't infer semantic coverage.

    'Implemented' denotes the explicitly selected static chain, not a passed
    regression. Execution is separate unless commissioning requires it.
    """
    from review_snapshot import artifact_error
    verify_inventory(manifest, inventory)
    policy = matrix_policy(inventory["spec"])
    tasks = {task["id"]: task for task in manifest["tasks"]}
    completed = {row["task_id"] for row in ledger["tasks"] if row["status"] == "completed"}
    scopes = {identity: {path.split(" -> ")[-1] for path in task["files"]} for identity, task in tasks.items()}
    all_paths = set().union(*scopes.values()) if scopes else set()
    working_inputs = {path: manifest["snapshot"]["files"][path]["sha256"] for path in all_paths if path in manifest["snapshot"]["files"]}
    full = bool(tasks) and all(task["scan_scope"] == "full" for task in tasks.values())
    authority_paths = {group["path"] for group in inventory["lists"]}
    authorities = {(group["kind"], item["id"]): {"kind": group["kind"], "id": item["id"], "title": item["title"],
        "authority": {"path": group["path"], "content_version": group["content_version"],
                      "context": {key: value for key, value in group["context"].items() if key != "row_dispositions"},
                      "row": item["row"], "id_cell": item["id_cell"], "title_cell": item["title_cell"],
                      **({"id_origin": item["id_origin"], "source_context": item["source_context"],
                          "mapping_reason": item["mapping_reason"]} if "id_origin" in item else {}),
                      **({"source_selection": item["source_selection"], "part_reason": item["part_reason"]}
                         if "source_selection" in item else {})}}
        for group in inventory["lists"] for item in group["items"]}
    contributions = {identity: {field: [] for field in FACETS} for identity in authorities}
    links = {identity: set() for identity in authorities}
    seen = set()
    rejected = []
    run_inputs = policy.get("execution_artifacts", [])
    run_audit, run_cache = [], {}
    snapshot = manifest["snapshot"]
    revision = manifest["resolved_target"]
    configuration = policy["expected_run_configuration"]

    def read_run(path):
        name = captured_run_name(snapshot, path)
        if name not in run_cache:
            try:
                run_cache[name] = load_run_states(snapshot, name, revision, configuration, working_inputs), None
            except TraceError as exc:
                run_cache[name] = None, str(exc)
        return run_cache[name]

    normalized = [captured_run_name(snapshot, path) for path in run_inputs]
    if len(normalized) != len(set(normalized)):
        raise TraceError("execution_artifacts 引用了同一个捕获制品，不可用绝对/相对路径重复声明")
    for path in normalized:
        states, error = read_run(path)
        if error:
            run_audit.append({"path": path, "status": "rejected", "reason": error})
            continue
        matched = 0
        for case_id, state in states.items():
            identity = ("testcase", case_id)
            if identity not in authorities:
                continue
            matched += 1
            detail = "按权威 Testcase ID 精确匹配捕获的运行记录；不代表技术覆盖正确。"
            contributions[identity]["execution"].append({"origin": "declared-run-artifact", "state": state, "reason": detail,
                "run_revision": revision, "run_configuration": configuration,
                "evidence": [{"kind": "test_or_log", "path": path, "detail": detail}]})
        run_audit.append({"path": path, "status": "validated", "recorded": len(states), "matched": matched,
                          "outside_inventory": len(states) - matched})
    for result_index, result in enumerate(results, 1):
        if not isinstance(result, dict):
            continue
        values = result.get("traceability_observations", [])
        if not isinstance(values, list):
            rejected.append({"result_index": result_index, "reasons": ["traceability_observations 必须是数组"]})
            continue
        task_id = result.get("task_id") if isinstance(result.get("task_id"), str) else None
        for index, item in enumerate(values, 1):
            errors = []
            identity = None
            if not isinstance(item, dict) or not isinstance(item.get("item_kind"), str) or not isinstance(item.get("item_id"), str):
                errors.append("观察必须明确 item_kind 和 item_id")
            else:
                identity = (item["item_kind"], item["item_id"])
                if identity not in authorities:
                    errors.append("观察未对应权威条目")
                if item.get("inventory_fingerprint") != inventory["fingerprint"]:
                    errors.append("观察绑定其他权威清单库存")
                if not isinstance(task_id, str) or task_id not in completed:
                    errors.append("观察所属任务没有有效完成记录")
                facets = item.get("facets")
                if not isinstance(facets, dict) or not facets or any(key not in FACETS for key in facets):
                    errors.append("facets 必须是已知追溯方面的非空对象")
                    facets = {}
                linked = item.get("testcase_ids", [])
                if not isinstance(linked, list) or any(not isinstance(link, str) or ("testcase", link) not in authorities for link in linked):
                    errors.append("testcase_ids 必须对应本次权威 Testcase 条目")
                elif linked and (identity[0] != "feature" or not isinstance(facets.get("testcase"), dict) or
                                 facets["testcase"].get("state") != "present"):
                    errors.append("testcase_ids 必须由同一条 Feature 的 testcase: present 证据支持")
                for field, claim in facets.items():
                    if not isinstance(claim, dict):
                        errors.append(f"{field} 观察必须是对象")
                        continue
                    state = claim.get("state")
                    if field == "execution" and identity[0] == "feature" and state != "unverified":
                        errors.append("Feature 执行状态须从关联 Testcase 汇总，不能直接声明通过")
                    allowed = ("passed", "failed", "not_run", "unverified") if field == "execution" else ("present", "stub", "missing", "unverified") if field in ("implementation", "testcase") else ("present", "missing", "unverified")
                    if state not in allowed:
                        errors.append(f"{field} state 不合法")
                    if prose_error(claim.get("reason")):
                        errors.append(f"{field} reason 须解释实际关联或缺口，中文说明可保留英文术语")
                    optional_evidence = claim.get("evidence", [])
                    if not isinstance(optional_evidence, list) or any(not isinstance(proof, dict) for proof in optional_evidence):
                        errors.append("evidence 必须是对象数组，未确认时可省略")
                    elif state in ("unverified", "missing"):
                        for proof in optional_evidence:
                            kind = proof.get("kind")
                            if kind not in ("source", "compiler", "test_or_log"):
                                errors.append("未确认观察的上下文证据类型不支持")
                                continue
                            error = artifact_error(manifest["snapshot"], {**proof, "kind": "source"} if kind == "compiler" else proof)
                            if error:
                                errors.append(error)
                                continue
                            if kind == "compiler":
                                errors.extend(compiler_check(proof) if compiler_check else ["compiler 上下文证据未经校验"])
                            if prose_error(proof.get("detail")):
                                errors.append("上下文证据 detail 须包含中文解释")
                    if state == "missing":
                        searched = claim.get("searched_paths")
                        if not isinstance(searched, list) or not searched or any(not isinstance(path, str) or path not in scopes.get(task_id, set()) for path in searched):
                            errors.append("局部 missing 须记录本任务实际检索的 searched_paths")
                    if state in ("present", "stub") or field == "execution" and state in ("passed", "failed", "not_run"):
                        evidence = claim.get("evidence")
                        if not isinstance(evidence, list) or not evidence:
                            errors.append(f"{field} 必须提供实际证据")
                        else:
                            if field != "execution" and not any(isinstance(proof, dict) and proof.get("kind") in ("source", "compiler") and isinstance(proof.get("path"), str) and proof["path"] not in authority_paths for proof in evidence):
                                errors.append("权威清单或同名条目本身不是实现、回归、checker 或 coverage 的证据")
                            for proof in evidence:
                                allowed_kinds = ("test_or_log",) if field == "execution" else ("source", "compiler")
                                if not isinstance(proof, dict) or proof.get("kind") not in allowed_kinds:
                                    errors.append(f"{field} 证据类型不符合静态/运行边界")
                                    continue
                                kind = proof["kind"]
                                error = artifact_error(manifest["snapshot"], {**proof, "kind": "source"} if kind == "compiler" else proof)
                                if error:
                                    errors.append(error)
                                    continue
                                if kind == "compiler":
                                    errors.extend(compiler_check(proof) if compiler_check else ["compiler 证据未通过正式审查 evidence 校验"])
                                if prose_error(proof.get("detail")):
                                    errors.append("证据 detail 须说明它为何支持当前条目的关联，不仅是同名文件")
                                if kind in ("source", "compiler"):
                                    path = proof.get("path")
                                    owners = {owner for owner, paths in scopes.items() if isinstance(path, str) and path in paths}
                                    if not owners or not owners.issubset(completed):
                                        errors.append("关联源码不在已完成审查任务范围中")
                        if field == "execution":
                            expected = policy["expected_run_configuration"]
                            if not isinstance(expected, str) or not expected.strip() or claim.get("run_configuration") != expected:
                                errors.append("执行证据配置未声明或不匹配本次审查")
                            if claim.get("run_revision") != manifest["resolved_target"]:
                                errors.append("执行证据版本与固定目标不匹配")
                            if manifest["resolved_target"] == "WORKING":
                                if claim.get("run_input_sha256") != working_inputs:
                                    errors.append("WORKING 执行证据须明确同一审查范围的输入内容版本")
                            if isinstance(evidence, list):
                                for proof in evidence:
                                    if isinstance(proof, dict) and proof.get("kind") == "test_or_log" and isinstance(proof.get("path"), str):
                                        states, error = read_run(proof["path"])
                                        if error is None and states.get(identity[1]) != state:
                                            error = "执行观察与运行制品中的 testcase ID/结果不一致"
                                        if error:
                                            errors.append(error)
                if isinstance(task_id, str) and identity in authorities and (task_id, identity) in seen:
                    errors.append("同一任务对同一权威条目重复返回观察")
            if errors:
                rejected.append({"result_index": result_index, "index": index, "item_kind": item.get("item_kind") if isinstance(item, dict) else None,
                                 "item_id": item.get("item_id") if isinstance(item, dict) else None, "reasons": errors})
                continue
            seen.add((task_id, identity))
            links[identity].update(linked)
            for field, claim in facets.items():
                contributions[identity][field].append({**claim, "task_id": task_id})
    rows = []
    for identity, item in authorities.items():
        facets = {}
        for field in FACETS:
            claims = contributions[identity][field]
            positive = [claim for claim in claims if claim["state"] in ("present", "stub", "passed", "failed", "not_run")]
            states = {claim["state"] for claim in positive}
            reasons = [claim["reason"] for claim in claims]
            state = "unverified"
            if len(states) == 1:
                state = next(iter(states))
            elif len(states) > 1:
                reasons.append("任务间关联结论冲突，不能择优宣称实现或通过")
            elif field != "execution" and full and ledger["status"] == "complete":
                searched = set().union(*(set(claim.get("searched_paths", [])) for claim in claims if claim["state"] == "missing"))
                if all_paths and searched == all_paths:
                    state = "missing"
                elif any(claim["state"] == "missing" for claim in claims):
                    reasons.append("局部未找到不能证明选定范围全局缺失")
            elif any(claim["state"] == "missing" for claim in claims):
                reasons.append("变更审查或未完成任务不能证明全局缺失")
            facets[field] = {"state": state, "reasons": reasons or ["没有经过校验的关联观察"], "contributions": claims}
        required_fields = policy["required_facets"][identity[0]] + (["execution"] if policy["require_execution"] and identity[0] == "testcase" else [])
        rows.append({**item, "facets": facets, "testcase_ids": sorted(links[identity]),
                     "observed": any(contributions[identity][field] for field in FACETS),
                     "reviewed": all(contributions[identity][field] for field in required_fields),
                     "unreviewed_facets": [field for field in required_fields if not contributions[identity][field]]})
    by_id = {(row["kind"], row["id"]): row for row in rows}
    for row in rows:
        if row["kind"] == "feature" and row["facets"]["testcase"]["state"] == "present":
            if not row["testcase_ids"] or any(by_id[("testcase", identity)]["facets"]["implementation"]["state"] != "present" for identity in row["testcase_ids"]):
                row["facets"]["testcase"]["state"] = "unverified"
                row["facets"]["testcase"]["reasons"].append("关联 Testcase 未提供有效实现观察，不能只凭名称宣称关联实现")
        if row["kind"] == "feature" and row["facets"]["testcase"]["state"] != "present":
            row["facets"]["execution"]["reasons"].append("没有经校验的 Feature 与已实现 Testcase 关联，不能汇总其运行结果")
            if policy["require_execution"]:
                row["reviewed"] = False
                row["unreviewed_facets"].append("execution")
        if row["kind"] == "feature" and row["facets"]["testcase"]["state"] == "present":
            case_rows = [by_id[("testcase", identity)] for identity in row["testcase_ids"]]
            outcomes = {case["facets"]["execution"]["state"] for case in case_rows}
            state = "failed" if "failed" in outcomes else next(iter(outcomes)) if len(outcomes) == 1 else "unverified"
            row["facets"]["execution"] = {"state": state, "reasons": ["按提供的关联用例汇总；不代表全部需求场景已覆盖。"],
                "contributions": [{**claim, "testcase_id": case["id"]} for case in case_rows for claim in case["facets"]["execution"]["contributions"]]}
            if policy["require_execution"] and any("execution" in case["unreviewed_facets"] for case in case_rows):
                row["reviewed"] = False
                row["unreviewed_facets"].append("execution")
        required = policy["required_facets"][row["kind"]]
        states = [row["facets"][field]["state"] for field in required]
        execution = row["facets"]["execution"]["state"]
        if all(state == "present" for state in states) and (not policy["require_execution"] or execution == "passed"):
            status = "Implemented"
        elif any(state in ("present", "stub") for state in states):
            status = "Partial"
        elif all(state == "missing" for state in states):
            status = "Missing"
        else:
            status = "Unverified"
        row["status"] = status
        row["required_facets"] = required
    coverage_inputs = policy.get("line_coverage_artifacts", [])
    coverage_summary = {}
    coverage_audit = []
    if coverage_inputs:
        from line_coverage import bind_lcov, read_captured_bytes

        def read_coverage(path):
            return read_captured_bytes(snapshot, path)

        names = [captured_run_name(snapshot, path) for path in coverage_inputs]
        if len(set(names)) != len(names):
            raise TraceError("line_coverage_artifacts 不允许绝对/相对路径重复声明")
        selected = {path: snapshot["files"][path] for path in working_inputs}
        anchors = {}
        for row in rows:
            facet = row["facets"]["coverage"]
            if facet["state"] != "present":
                continue
            locations = {(proof["path"], proof["line"]) for claim in facet["contributions"] if claim["state"] == "present"
                         for proof in claim.get("evidence", []) if proof.get("kind") in {"source", "compiler"}
                         and isinstance(proof.get("path"), str) and type(proof.get("line")) is int}
            for location in sorted(locations):
                anchors.setdefault(location, []).append(row)
        for name in names:
            try:
                counts, summary = bind_lcov(read_coverage(name), read_coverage, selected, revision, configuration, working_inputs)
            except (ValueError, OSError) as exc:
                coverage_audit.append({"path": name, "status": "rejected", "reason": str(exc)})
                continue
            for (path, line), items in anchors.items():
                hits = counts.get(path, {}).get(line)
                if hits is None:
                    continue
                for row in items:
                    row.setdefault("line_coverage", []).append({"artifact": name, "path": path, "line": line, "hits": hits})
            coverage_audit.append({"path": name, "status": "validated", **summary})
        coverage_summary = {"line_coverage_audit": coverage_audit}
    complete = (ledger["status"] == "complete" and all(row["reviewed"] for row in rows) and not rejected
                and all(entry["status"] == "validated" for entry in run_audit + coverage_audit))
    return {"format": "chip-review-traceability-matrix/v1", "inventory_fingerprint": inventory["fingerprint"],
            "manifest_fingerprint": manifest["fingerprint"], "policy": policy, "scan_scope": "full" if full else "diff",
            "status": "complete" if complete else "partial",
            "rows": rows, "rejected_observations": rejected,
            "authority_row_audit": [{"kind": group["kind"], "path": group["path"], "context": group["context"]}
                                    for group in inventory["lists"] if "row_dispositions" in group["context"]],
            "counts": {status: sum(row["status"] == status for row in rows) for status in ("Implemented", "Partial", "Missing", "Unverified")},
            "execution_counts": {state: sum(row["kind"] == "testcase" and row["facets"]["execution"]["state"] == state for row in rows) for state in ("passed", "failed", "not_run", "unverified")},
            "unreviewed_items": [{"kind": row["kind"], "id": row["id"]} for row in rows if not row["reviewed"]],
            **({"execution_artifact_audit": run_audit} if run_inputs else {}),
            **coverage_summary,
            "interpretation": "结构与绑定校验不证明业务覆盖正确；Implemented 默认仅静态链，运行状态单列；coverage 关联不表示覆盖率达成"}
