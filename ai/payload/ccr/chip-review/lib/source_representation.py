"""Frozen document input, not a spreadsheet calculation or rendering engine.

Every XML part and meaningful cell is delivered. Unknown binary parts remain
explicitly present and disqualify complete document interpretation; opaque
bytes are not a substitute for a supported decoder or actual visual evidence.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import zipfile

from traceability import MAX_INPUT, MAX_MEMBER, MAX_EXPANDED, TraceError, local, xlsx_rows, xml


class RepresentationError(ValueError):
    pass


def xlsx_representation(data):
    if len(data) > MAX_INPUT:
        raise RepresentationError("XLSX 输入超过 64 MiB；不截断")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as error:
        raise RepresentationError("XLSX 不是完整 ZIP") from error
    with archive:
        entries = archive.infolist()
        names = [entry.filename for entry in entries]
        if len(names) != len(set(names)) or len(names) > 20_000:
            raise RepresentationError("XLSX 存在重复/过多 ZIP 部件")
        if any(PurePosixPath(name).is_absolute() or ".." in PurePosixPath(name).parts or "\\" in name for name in names):
            raise RepresentationError("XLSX 部件路径不安全")
        if sum(entry.file_size for entry in entries) > MAX_EXPANDED or any(entry.file_size > MAX_MEMBER for entry in entries):
            raise RepresentationError("XLSX 解压尺寸超过明确上限；不截断")
        try:
            book = xml(archive.read("xl/workbook.xml"))
            sheets = [node.get("name") for node in book.iter() if local(node.tag) == "sheet"]
            if not sheets or len(set(sheets)) != len(sheets) or any(not isinstance(name, str) or not name for name in sheets):
                raise RepresentationError("XLSX 工作表名无效或重复")
            records = [{"kind": "workbook", "representation": "xlsx-xml-and-cells/v1", "sheets": sheets,
                        "policy": "literal cells plus all original XML parts; formula caches are not recalculated or execution evidence; no rendered/visual claim"}]
            for sheet in sheets:
                rows, context = xlsx_rows(data, {"sheet": sheet})
                records.append({"kind": "sheet", "name": sheet, "physical_row_count": len(rows),
                                "merges": [[list(start), list(end)] for start, end in context["merges"]]})
                for number, values in rows:
                    meaningful = [cell for cell in values.values() if cell["value"] or "formula" in cell]
                    if meaningful:
                        records.append({"kind": "cells", "sheet": sheet, "row": number, "cells": meaningful})
            opaque = []
            for entry in sorted(entries, key=lambda item: item.filename):
                if entry.is_dir():
                    records.append({"kind": "directory", "path": entry.filename})
                    continue
                part = archive.read(entry.filename)
                digest = hashlib.sha256(part).hexdigest()
                looks_xml = part.lstrip().startswith(b"<") or part.startswith((b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff"))
                if entry.filename.endswith((".xml", ".rels", ".vml")) or looks_xml:
                    xml(part)  # Reject DTD/entity and malformed parts, including annotations.
                    try:
                        literal = part.decode("utf-8")
                    except UnicodeDecodeError as error:
                        raise RepresentationError(f"XML 部件目前需要 UTF-8 字面源，不能有损改写：{entry.filename}") from error
                    records.append({"kind": "xml_part", "path": entry.filename, "sha256": digest, "text": literal})
                else:
                    opaque.append({"path": entry.filename, "sha256": digest, "bytes": len(part),
                                   "reason": "二进制部件尚无受支持解释器；不能以 base64 送达声称已审查其含义"})
                    records.append({"kind": "opaque_part", **opaque[-1], "base64": base64.b64encode(part).decode("ascii")})
            records.append({"kind": "interpretation_boundary", "opaque_parts": opaque,
                            "complete_interpretation_input": not opaque,
                            "policy": "opaque content retained, not silently omitted; no formula calculation, spreadsheet rendering or comprehension proof"})
        except (KeyError, RuntimeError, NotImplementedError, zipfile.BadZipFile, TraceError) as error:
            raise RepresentationError(str(error)) from error
    text = "".join(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n" for record in records)
    metadata = {"kind": "xlsx-xml-and-cells/v1", "projection_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                "projection_characters": len(text), "projection_bytes": len(text.encode("utf-8")),
                "projection_lines": len(records), "sheet_count": len(sheets), "package_part_count": len(entries),
                "opaque_parts": opaque, "complete_interpretation_input": not opaque}
    return text, metadata


def representation(name, raw):
    if Path(name).suffix.lower() == ".xlsx":
        return xlsx_representation(raw)
    try:
        return raw.decode("utf-8"), {"kind": "utf8-text/v1", "complete_interpretation_input": True}
    except UnicodeDecodeError as error:
        raise RepresentationError("分配文件不是受支持的 UTF-8 文本或 XLSX；不能静默跳过") from error
