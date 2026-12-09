"""Explicit source-row identities and ancestry; never infer or discard rows."""
from __future__ import annotations

import hashlib

from traceability import TraceError, MAX_ROWS, MAX_TEXT, canonical_hash


def mapped_list(data, rows, context, spec):
    mapping = spec.get("row_mapping")
    policy = spec.get("id_policy", "text")
    if policy not in ("text", "raw_numeric", "source_locator"):
        raise TraceError("映射 id_policy 须为 text/raw_numeric/source_locator")
    if any(key in spec for key in ("header_row", "id_column", "title_column")):
        raise TraceError("row_mapping 使用原始单元格定位，不能混用自动表头/列选择")
    if not isinstance(mapping, list) or not mapping or len(mapping) > MAX_ROWS:
        raise TraceError("row_mapping 须为非空、未超限的逐行声明数组")
    populated = {number: values for number, values in rows
                 if any(cell["value"].strip() or "formula" in cell for cell in values.values())}
    declarations = {}
    for entry in mapping:
        if not isinstance(entry, dict) or set(entry) - {"row", "role", "reason", "id_cell", "title_cell", "parent_rows", "parts", "nonitem_spans"}:
            raise TraceError("row_mapping 含未知字段或非对象声明")
        number = entry.get("row")
        if type(number) is not int or number not in populated or number in declarations:
            raise TraceError(f"映射行不存在、为空或重复：{number}")
        if entry.get("role") not in ("item", "context", "header"):
            raise TraceError("行角色须为 item/context/header；不支持静默 exclude")
        reason = entry.get("reason")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > MAX_TEXT:
            raise TraceError(f"每个映射行须声明身份/去向理由：{number}")
        parents = entry.get("parent_rows", [])
        if not isinstance(parents, list) or len(parents) > 32 or any(type(parent) is not int for parent in parents) or len(parents) != len(set(parents)):
            raise TraceError("parent_rows 须为不重复、最多 32 个实际行号")
        if entry["role"] != "item" and any(key in entry for key in ("id_cell", "title_cell", "parts", "nonitem_spans")):
            raise TraceError("只有 item 行可指定 ID/标题单元格")
        if "parts" in entry:
            parts = entry["parts"]
            if any(key in entry for key in ("id_cell", "title_cell")) or not isinstance(parts, list) or not 1 <= len(parts) <= MAX_ROWS:
                raise TraceError("parts 须为非空的独立条目声明，不混用行级 ID/标题")
            for part in parts:
                if not isinstance(part, dict) or set(part) - {"title_cell", "title_span", "id_cell", "id_span", "reason"}:
                    raise TraceError("parts 含未知字段或非对象")
                if not isinstance(part.get("reason"), str) or not part["reason"].strip() or len(part["reason"]) > MAX_TEXT:
                    raise TraceError("每个子条目须声明原始身份/拆分理由")
        elif "nonitem_spans" in entry:
            raise TraceError("nonitem_spans 仅用于显式 parts 拆分")
        declarations[number] = entry
    if set(declarations) != set(populated):
        missing = sorted(set(populated) - set(declarations))
        raise TraceError(f"row_mapping 未给所有非空行声明去向；缺少 {len(missing)} 行，前 20 个：{missing[:20]}")

    labels = {}
    fields = {}
    ancestors = {}
    ledger = []
    audits_by_row = {}
    for number in sorted(populated):
        entry, values = declarations[number], populated[number]
        for parent in entry.get("parent_rows", []):
            if parent >= number or declarations.get(parent, {}).get("role") not in ("context", "item"):
                raise TraceError(f"parent_rows 须指向前序 context/item 行，不能猜测继承或引用循环：{number}/{parent}")
        inherited = set()
        for parent in entry.get("parent_rows", []):
            inherited.add(parent)
            inherited.update(ancestors[parent])
        if len(inherited) > 256:
            raise TraceError("单条映射上下文超过 256 行；不截断祖先")
        ancestors[number] = inherited
        if entry["role"] == "header":
            if any("formula" in cell for cell in values.values()):
                raise TraceError("映射表头不能来自未重算公式缓存")
            labels = {column: cell["value"].strip() for column, cell in values.items()}
        fields[number] = [{"column": column + 1, "header": labels.get(column, ""), **cell}
                          for column, cell in sorted(values.items())]
        audit = {"row": number, "role": entry["role"], "reason": entry["reason"],
                 "parent_rows": list(entry.get("parent_rows", [])),
                 "cells": [cell["cell"] for cell in values.values() if cell["value"].strip() or "formula" in cell]}
        if entry["role"] != "item":
            audit["fields"] = fields[number]
        ledger.append(audit)
        audits_by_row[number] = audit

    def selected_cell(number, key, numeric=False, selection=None):
        locator = (selection if selection is not None else declarations[number]).get(key)
        matches = [cell for cell in populated[number].values() if cell["cell"] == locator]
        if not isinstance(locator, str) or len(matches) != 1:
            raise TraceError(f"{key} 必须定位该 item 行的实际单元格：{number}")
        cell = matches[0]
        if "formula" in cell or not cell["value"].strip():
            raise TraceError(f"权威 ID/标题须为非空字面值，不能使用公式缓存：{locator}")
        if cell["datatype"] != "text" and not (numeric and cell["datatype"] == "n"):
            raise TraceError(f"权威 ID/标题须为文本；数值 ID 需声明 raw_numeric：{locator}")
        column = next(column for column, value in populated[number].items() if value is cell)
        for (start_col, start_row), (end_col, end_row) in context.get("merges", []):
            if start_row <= number <= end_row and start_col <= column <= end_col:
                raise TraceError(f"item ID/标题处于合并单元格；不能猜测填充：{locator}")
        return cell

    def span(cell, value, absent=False):
        if absent:
            return [0, len(cell["value"])]
        if not isinstance(value, list) or len(value) != 2 or any(type(number) is not int for number in value) or not 0 <= value[0] < value[1] <= len(cell["value"]):
            raise TraceError("字符 span 须为原始字面单元格内的 [start,end)，使用 Unicode 字符而非字节")
        return list(value)

    items, seen = [], set()
    content_sha = hashlib.sha256(data).hexdigest()
    for number in sorted(populated):
        entry = declarations[number]
        if entry["role"] != "item":
            continue
        parts = entry.get("parts", [entry])
        selected_titles, occupied, row_ids = {}, {}, []
        for part in parts:
            title = selected_cell(number, "title_cell", selection=part)
            title_span = span(title, part.get("title_span"), absent="title_span" not in part)
            title_value = title["value"][title_span[0]:title_span[1]].strip()
            if not title_value:
                raise TraceError("子条目标题不能只是空白")
            selected_titles[title["cell"]] = title
            occupied.setdefault(title["cell"], []).append(title_span)
            selection = {"title_cell": title["cell"], "title_span": title_span}
            if policy == "source_locator":
                if "id_cell" in part or "id_span" in part:
                    raise TraceError("source_locator 不同时声明业务 ID 单元格")
                locator = {"path": spec["path"], "sha256": content_sha,
                    "sheet": context.get("sheet"), "table_index": context.get("table_index"), "row": number}
                if "parts" in entry:
                    locator["selection"] = selection
                identity = "source:" + canonical_hash(locator)
                id_cell, origin = f"row:{number}", "source_locator_not_business_id"
            else:
                identifier = selected_cell(number, "id_cell", numeric=policy == "raw_numeric", selection=part)
                if identifier["cell"] == title["cell"]:
                    raise TraceError("业务 ID 和标题必须为不同单元格")
                if "id_span" in part and identifier["datatype"] != "text":
                    raise TraceError("不能对子项数值 ID 分割原始数值")
                id_span = span(identifier, part.get("id_span"), absent="id_span" not in part)
                identity = identifier["value"][id_span[0]:id_span[1]].strip()
                if not identity:
                    raise TraceError("子条目 ID 不能只是空白")
                selection.update(id_cell=identifier["cell"], id_span=id_span)
                if "parts" in entry:
                    selected_titles[identifier["cell"]] = identifier
                    occupied.setdefault(identifier["cell"], []).append(id_span)
                id_cell, origin = identifier["cell"], "literal_declared_id"
            if identity in seen:
                raise TraceError(f"权威清单重复 ID：{identity}")
            seen.add(identity)
            row_ids.append(identity)
            items.append({"id": identity, "title": title_value, "row": number,
                      "id_cell": id_cell, "id_origin": origin, "title_cell": title["cell"],
                      "mapping_reason": entry["reason"], "fields": fields[number],
                      **({"source_selection": selection, "part_reason": part["reason"]} if "parts" in entry else {}),
                      "source_context": [{"row": parent, "role": declarations[parent]["role"], "reason": declarations[parent]["reason"],
                                          "fields": fields[parent]} for parent in sorted(ancestors[number])]})
            if len(items) > MAX_ROWS:
                raise TraceError("拆分后条目总数超过明确上限；不截断")
        if "parts" in entry:
            remainders = entry.get("nonitem_spans", [])
            if not isinstance(remainders, list) or len(remainders) > MAX_ROWS:
                raise TraceError("nonitem_spans 须为未超限的显式非条目片段数组")
            audit_parts = []
            for remainder in remainders:
                if not isinstance(remainder, dict) or set(remainder) != {"cell", "span", "reason"} or not isinstance(remainder["cell"], str) or remainder["cell"] not in selected_titles:
                    raise TraceError("非条目片段须来自本行已选择标题单元格并声明理由")
                if not isinstance(remainder["reason"], str) or not remainder["reason"].strip() or len(remainder["reason"]) > MAX_TEXT:
                    raise TraceError("非条目片段须有明确身份理由")
                cell = selected_titles[remainder["cell"]]
                extent = span(cell, remainder["span"])
                occupied[cell["cell"]].append(extent)
                audit_parts.append({**remainder, "text": cell["value"][extent[0]:extent[1]]})
            for address, ranges in occupied.items():
                cursor, literal = 0, selected_titles[address]["value"]
                for start, end in sorted(ranges):
                    if start < cursor or literal[cursor:start].strip():
                        raise TraceError("子条目标题片段重叠或留下未声明非空文字；不得猜分隔符或静默遗漏")
                    cursor = end
                if literal[cursor:].strip():
                    raise TraceError("子条目标题单元格有未声明剩余文字")
            audit = audits_by_row[number]
            audit.update(item_ids=row_ids, item_count=len(row_ids), nonitem_spans=audit_parts,
                         parts=[{"id": item["id"], **item["source_selection"], "reason": item["part_reason"]}
                                for item in items[-len(parts):]])
    if not items:
        raise TraceError("映射没有 item，不能将全部章节/表头宣称为权威条目")
    metadata = {key: value for key, value in context.items() if key != "merges"}
    metadata.update(mapping_policy="explicit-row-dispositions-not-semantic-approval", id_policy=policy,
                    populated_row_count=len(populated), row_dispositions=ledger,
                    role_counts={role: sum(entry["role"] == role for entry in declarations.values())
                                 for role in ("item", "context", "header")})
    if any("parts" in entry for entry in declarations.values()):
        metadata["mapped_item_count"] = len(items)
    used_context = set().union(*(ancestors[item["row"]] for item in items))
    metadata["unreferenced_context_rows"] = [number for number, entry in sorted(declarations.items())
                                             if entry["role"] == "context" and number not in used_context]
    return items, metadata
