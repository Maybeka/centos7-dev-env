"""Content-addressed review inputs, independent of checkout drift and model output."""
from __future__ import annotations

import hashlib
import json
import os
import posixpath
from pathlib import Path, PurePosixPath
import subprocess
import shutil
import tempfile
import xml.etree.ElementTree as ET
import copy
from contextlib import contextmanager
from contextvars import ContextVar


class SnapshotError(RuntimeError):
    pass


EXCLUDED = {".git", ".svn", ".chip-review", ".local-test", "__pycache__", ".venv", "node_modules", "ccr-runtime", "__MACOSX"}


def path_allowed(name: str) -> bool:
    path = PurePosixPath(name)
    return bool(name) and not path.is_absolute() and ".." not in path.parts and not any(part in EXCLUDED or part.startswith("._") for part in path.parts) and path.name != ".DS_Store"


def canonical_hash(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def run(repo: Path, *args: str) -> str:
    result = subprocess.run(args, cwd=repo, capture_output=True, check=False, text=True)
    if result.returncode:
        raise SnapshotError(result.stderr.strip() or f"{args[0]} failed")
    return result.stdout


def working_paths(repo: Path, vcs: str, include_unversioned: bool = False) -> list[str]:
    if vcs == "git":
        args = ["git", "ls-files", "-z", "--cached"]
        if include_unversioned:
            args += ["--others", "--exclude-standard"]
        names = run(repo, *args).split("\0")
        gitlinks = [record.split("\t", 1)[1] for record in run(repo, "git", "ls-files", "--stage", "-z").split("\0") if record.startswith("160000 ") and "\t" in record]
        for name in gitlinks:
            if not path_allowed(name):
                continue
            child = repo / name
            if not (child / ".git").exists():
                raise SnapshotError(f"Git submodule 未初始化，不能声明全量输入：{name}")
            names.extend(f"{name}/{path}" for path in working_paths(child, "git", include_unversioned))
    else:
        root = ET.fromstring(run(repo, "svn", "status", "--xml", "--verbose", "--ignore-externals", "."))
        names = []
        for entry in root.findall(".//entry"):
            state = entry.find("wc-status")
            name = entry.get("path", "").removeprefix("./")
            if state is None:
                continue
            item = state.get("item")
            if item in {"normal", "modified", "added", "replaced", "conflicted"}:
                names.append(name)
            elif item == "unversioned" and include_unversioned and path_allowed(name):
                path = repo / name
                names.extend(p.relative_to(repo).as_posix() for p in path.rglob("*") if p.is_file()) if path.is_dir() else names.append(name)
    return sorted({name for name in names if path_allowed(name) and ((repo / name).is_file() or (repo / name).is_symlink())})


def resolve_file_links(links: dict, ordinary: set) -> dict:
    """Resolve only file aliases in the captured namespace, never the live FS."""
    resolved = {}
    for name in links:
        current, seen = name, set()
        while current in links:
            if current in seen or len(seen) >= 128:
                raise SnapshotError(f"symlink 循环或链过长：{name}")
            seen.add(current)
            target = links[current]
            try:
                encoded_size = len(target.encode("utf-8")) if isinstance(target, str) else 0
            except UnicodeEncodeError as exc:
                raise SnapshotError(f"symlink 目标不是 UTF-8：{current}") from exc
            if not isinstance(target, str) or not target or "\0" in target or encoded_size > 4096 or PurePosixPath(target).is_absolute():
                raise SnapshotError(f"symlink 目标不是受控仓库相对文件：{current}")
            current = posixpath.normpath(posixpath.join(posixpath.dirname(current), target))
            if not path_allowed(current):
                raise SnapshotError(f"symlink 目标越界或属于排除目录：{name}")
        if current not in ordinary:
            raise SnapshotError(f"symlink 目标未捕获或为目录：{name} -> {current}")
        resolved[name] = current
    return resolved


def capture_git_objects(repo: Path, revision: str, save, prefix: str = "", links=None, ordinary=None) -> None:
    top_level = links is None
    links = {} if links is None else links
    ordinary = {} if ordinary is None else ordinary
    # cat-file avoids git archive's export-ignore silently dropping tracked code.
    records = run(repo, "git", "ls-tree", "-r", "-z", revision).split("\0")
    with subprocess.Popen(["git", "cat-file", "--batch"], cwd=repo, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
        assert process.stdin is not None and process.stdout is not None
        for record in records:
            if not record:
                continue
            header, name = record.split("\t", 1)
            mode, kind, oid = header.split()
            name_in_snapshot = prefix + name
            if not path_allowed(name_in_snapshot):
                continue
            if kind == "commit":
                child = repo / name
                if not (child / ".git").exists() or child.is_symlink():
                    raise SnapshotError(f"历史 submodule 对象不可及：{name_in_snapshot}")
                capture_git_objects(child, oid, save, name_in_snapshot + "/", links, ordinary)
                continue
            if kind != "blob":
                raise SnapshotError(f"未支持的 Git 对象：{name_in_snapshot}")
            process.stdin.write((oid + "\n").encode())
            process.stdin.flush()
            fields = process.stdout.readline().split()
            if len(fields) != 3 or fields[1] != b"blob":
                raise SnapshotError(f"无法读取 Git 对象：{name_in_snapshot}")
            size = int(fields[2])
            if mode == "120000" and size > 4096:
                raise SnapshotError(f"symlink 目标过长：{name_in_snapshot}")
            data = process.stdout.read(size)
            if len(data) != size or process.stdout.read(1) != b"\n":
                raise SnapshotError("Git 对象响应被截断")
            if mode == "120000":
                try:
                    links[name_in_snapshot] = data.decode("utf-8")
                except UnicodeDecodeError as exc:
                    raise SnapshotError(f"symlink 目标不是 UTF-8：{name_in_snapshot}") from exc
            else:
                save(name_in_snapshot, data)
                ordinary[name_in_snapshot] = (repo, oid)
        process.stdin.close()
        if process.wait():
            raise SnapshotError("git cat-file 读取失败")
    if top_level:
        for name, target in resolve_file_links(links, set(ordinary)).items():
            source_repo, oid = ordinary[target]
            result = subprocess.run(["git", "cat-file", "blob", oid], cwd=source_repo, capture_output=True)
            if result.returncode:
                raise SnapshotError(f"symlink 的固定目标对象不可读：{name}")
            save(name, result.stdout, source_link={"target": links[name], "resolved_path": target})


def capture(repo: Path, vcs: str, ref: str, include_unversioned: bool = False,
            artifacts: tuple[str, ...] = (), snapshot_parent: Path | None = None, uvm_library: Path | None = None) -> dict:
    repo = repo.resolve()
    parent = snapshot_parent or repo / ".chip-review/snapshots"
    if snapshot_parent is not None and parent.resolve().is_relative_to(repo) and ".chip-review" not in parent.resolve().relative_to(repo).parts:
        raise SnapshotError("项目内快照目录必须位于 .chip-review，避免扫描自身")
    parent.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix="review-", dir=parent))
    project = directory / "project"
    project.mkdir()
    entries = {}
    def save(name: str, data: bytes, mode: int = 0o444, source_link=None):
        if not path_allowed(name):
            return
        destination = project / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
        destination.chmod(mode)
        try:
            line_count = len(data.decode("utf-8").splitlines())
        except UnicodeDecodeError:
            line_count = None
        entries[name] = {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data), "line_count": line_count}
        if source_link is not None:
            entries[name]["source_link"] = source_link
    if ref == "WORKING":
        revision = "WORKING"
        links = {}
        for name in working_paths(repo, vcs, include_unversioned):
            source = repo / name
            if source.is_symlink():
                links[name] = os.readlink(source)
                continue
            if not source.resolve().is_relative_to(repo):
                raise SnapshotError(f"快照不支持越界源码：{name}")
            if any(parent.is_symlink() for parent in source.parents if parent != repo and parent.is_relative_to(repo)):
                raise SnapshotError(f"WORKING 不支持目录 symlink：{name}")
            save(name, source.read_bytes())
        for name, target in resolve_file_links(links, set(entries)).items():
            save(name, (project / target).read_bytes(), source_link={"target": links[name], "resolved_path": target})
    elif vcs == "git":
        revision = run(repo, "git", "rev-parse", "--verify", f"{ref}^{{commit}}").strip()
        capture_git_objects(repo, revision, save)
    else:
        requested = ref.removeprefix("r")
        info = ET.fromstring(run(repo, "svn", "info", "--xml", "-r", requested, "."))
        entry = info.find("entry")
        if entry is None or entry.findtext("url") is None:
            raise SnapshotError("SVN revision 信息不完整")
        revision = entry.get("revision", requested)
        url = entry.findtext("url")
        export = directory / "svn-export"
        run(repo, "svn", "export", "--quiet", "--ignore-externals", "-r", revision, f"{url}@{revision}", str(export))
        links = {}
        for source in sorted(export.rglob("*")):
            name = source.relative_to(export).as_posix()
            if not path_allowed(name):
                continue
            if source.is_symlink():
                links[name] = os.readlink(source)
            elif source.is_file():
                save(name, source.read_bytes())
        for name, target in resolve_file_links(links, set(entries)).items():
            save(name, (project / target).read_bytes(), source_link={"target": links[name], "resolved_path": target})
        shutil.rmtree(export)
    materials = {}
    for argument in artifacts:
        original = Path(argument)
        original = original if original.is_absolute() else repo / original
        if not original.is_file() or original.is_symlink():
            raise SnapshotError(f"外部制品必须是普通文件：{argument}")
        original = original.resolve()
        data = original.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        name = f"materials/{digest}/{original.name}"
        destination = directory / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
        destination.chmod(0o444)
        try:
            count = len(data.decode("utf-8").splitlines())
        except UnicodeDecodeError:
            count = None
        key = original.relative_to(repo).as_posix() if original.is_relative_to(repo) else str(original)
        materials[key] = {"sha256": digest, "size": len(data), "line_count": count, "stored_path": name,
                          "version": f"sha256:{digest}"}
    libraries = {}
    if uvm_library is not None and uvm_library.is_dir():
        for original in sorted(uvm_library.rglob("*")):
            if original.is_symlink():
                raise SnapshotError(f"UVM library 不支持 symlink：{original}")
            if not original.is_file():
                continue
            name = "uvm/" + original.relative_to(uvm_library).as_posix()
            if not path_allowed(name):
                continue
            data = original.read_bytes()
            destination = directory / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)
            destination.chmod(0o444)
            libraries[name] = {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
    identity = {"repository": str(repo), "vcs": vcs, "revision": revision,
                "include_unversioned": include_unversioned, "files": entries, "materials": materials, "libraries": libraries}
    snapshot = {**identity, "root": str(project), "storage": str(directory), "uvm_root": str(directory / "uvm") if libraries else None,
                "snapshot_id": canonical_hash(identity)}
    verify(snapshot)
    return snapshot


_verification_scope = ContextVar('ccr_snapshot_readonly_verification',default=None)


@contextmanager
def verification_scope(snapshot: dict):
    """Two full checks around one read-only decision; never a persistent cache.

    Caller must not publish/commit the decision until scope exit succeeds.
    Owner source bytes and receipts remain independently checked by consumers.
    """
    if _verification_scope.get() is not None:
        raise SnapshotError('不允许嵌套快照校验范围')
    original=copy.deepcopy(snapshot);key=canonical_hash(original)
    _verify_full(original)
    token=_verification_scope.set(key)
    try:
        yield
    finally:
        _verification_scope.reset(token)
        if snapshot!=original:raise SnapshotError('锁内快照描述发生变化')
        _verify_full(original)


@contextmanager
def readonly_decision_scope(snapshot: dict):
    """Compose read-only audits of the SAME snapshot; no decision commits here.

    The outermost verification_scope owns both full checks. Metadata copies
    must not change, and another snapshot cannot borrow its cached identity.
    Existing verification_scope deliberately still rejects direct nesting.
    """
    active=_verification_scope.get()
    if active is None:
        with verification_scope(snapshot):yield
    else:
        expected=canonical_hash(snapshot)
        if expected!=active:raise SnapshotError('嵌套只读决策必须使用同一原始快照')
        try:yield
        finally:
            if canonical_hash(snapshot)!=expected:raise SnapshotError('嵌套只读快照描述发生变化')


def verify(snapshot: dict) -> None:
    key=_verification_scope.get()
    if key is not None and canonical_hash(snapshot)==key:return
    _verify_full(snapshot)


def _verify_full(snapshot: dict) -> None:
    if not isinstance(snapshot, dict) or not all(isinstance(snapshot.get(key), dict) for key in ("files", "materials", "libraries")):
        raise SnapshotError("快照结构不合法，请重新 prepare")
    if not all(isinstance(snapshot.get(key), str) and snapshot[key] for key in ("root", "storage", "snapshot_id", "repository", "vcs", "revision")):
        raise SnapshotError("快照缺少项目/版本/路径身份")
    identity = {k: v for k, v in snapshot.items() if k not in {"root", "storage", "snapshot_id", "uvm_root"}}
    if snapshot.get("snapshot_id") != canonical_hash(identity):
        raise SnapshotError("快照身份哈希不匹配")
    project = Path(snapshot["root"])
    if project.is_symlink() or not project.is_dir() or project.resolve() != (Path(snapshot["storage"]) / "project").resolve():
        raise SnapshotError("快照 project 目录不存在或为 symlink")
    actual = {path.relative_to(project).as_posix() for path in project.rglob("*") if path.is_file() or path.is_symlink()}
    if actual != set(snapshot["files"]):
        raise SnapshotError("快照文件集合发生变化")
    for name, entry in snapshot["files"].items():
        verify_file(project, name, entry)
    links = {}
    for name, entry in snapshot["files"].items():
        if "source_link" in entry:
            value = entry["source_link"]
            if not isinstance(value, dict) or set(value) != {"target", "resolved_path"}:
                raise SnapshotError("symlink 来源元数据不合法")
            links[name] = value["target"]
    for name, target in resolve_file_links(links, set(snapshot["files"]) - set(links)).items():
        entry = snapshot["files"][name]
        if entry["source_link"]["resolved_path"] != target or entry["sha256"] != snapshot["files"][target]["sha256"]:
            raise SnapshotError(f"symlink 来源与固定目标不一致：{name}")
    for entry in snapshot.get("materials", {}).values():
        verify_file(Path(snapshot["storage"]), entry["stored_path"], entry)
    for name, entry in snapshot.get("libraries", {}).items():
        verify_file(Path(snapshot["storage"]), name, entry)
    if snapshot.get("libraries"):
        library = Path(snapshot["uvm_root"])
        expected = {name.removeprefix("uvm/") for name in snapshot["libraries"]}
        actual = {p.relative_to(library).as_posix() for p in library.rglob("*") if p.is_file() or p.is_symlink()}
        if library.is_symlink() or library.resolve() != (Path(snapshot["storage"]) / "uvm").resolve() or actual != expected:
            raise SnapshotError("UVM library 文件集合发生变化")


def compiler_closure(snapshot: dict, summary: dict) -> dict:
    if not isinstance(summary, dict):
        raise SnapshotError("MCP 编译摘要不是对象")
    if summary.get("input_closure") != "all-source-buffers/v1":
        raise SnapshotError("MCP 未证明完整输入闭包，请部署 ccr3 补丁环境")
    project = summary.get("project")
    if not isinstance(project, dict) or project.get("project_root") != snapshot["root"]:
        raise SnapshotError("MCP 实际 project_root 不属于目标快照")
    if project.get("unsupported_filelist_entries"):
        raise SnapshotError("filelist 存在未支持条目，不能确认完整编译输入")
    for field in ("files", "filelists", "include_dirs"):
        if not isinstance(project.get(field), list) or not all(isinstance(item, str) for item in project[field]):
            raise SnapshotError(f"MCP 缺少有效编译输入字段 {field}")
    if not isinstance(summary.get("tracked_paths"), list) or not all(isinstance(name, str) for name in summary["tracked_paths"]):
        raise SnapshotError("MCP 缺少 tracked_paths")
    root = Path(snapshot["root"]).resolve()
    names = set(project.get("files", [])) | set(project.get("filelists", [])) | set(summary.get("tracked_paths", []))
    if not names:
        raise SnapshotError("MCP 没有返回实际编译输入")
    bound = {}
    for name in names:
        path = Path(name)
        path = (path if path.is_absolute() else root / path).resolve()
        if path.is_relative_to(root.resolve()):
            key = path.relative_to(root).as_posix()
            entry = snapshot["files"].get(key)
            if entry is None:
                raise SnapshotError(f"编译输入未纳入快照：{name}")
            bound[key] = entry["sha256"]
        elif snapshot.get("uvm_root") and path.is_relative_to(Path(snapshot["uvm_root"]).resolve()):
            key = "uvm/" + path.relative_to(snapshot["uvm_root"]).as_posix()
            entry = snapshot["libraries"].get(key)
            if entry is None:
                raise SnapshotError(f"UVM 输入未纳入快照：{name}")
            bound["@library/" + key] = entry["sha256"]
        else:
            raise SnapshotError(f"编译输入逃逸快照：{name}；请提供快照内的相对 filelist/依赖")
    for name in project.get("include_dirs", []):
        path = Path(name)
        path = (path if path.is_absolute() else root / path).resolve()
        if not path.is_relative_to(root.resolve()) and not (snapshot.get("uvm_root") and path.is_relative_to(Path(snapshot["uvm_root"]).resolve())):
            raise SnapshotError(f"include_dir 逃逸快照：{name}")
    if project.get("bundled_uvm") not in {None, snapshot.get("uvm_root")}:
        raise SnapshotError("使用了未固定版本的外部 UVM")
    return dict(sorted(bound.items()))


def verify_file(root: Path, name: str, entry: dict) -> Path:
    if not isinstance(entry, dict) or not isinstance(name, str) or not isinstance(entry.get("sha256"), str) or type(entry.get("size")) is not int:
        raise SnapshotError("快照文件元数据不完整")
    path = root / name
    if not path_allowed(name) or path.is_symlink() or not path.resolve().is_relative_to(root.resolve()) or not path.is_file():
        raise SnapshotError(f"证据路径不存在或越界：{name}")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != entry.get("sha256") or len(data) != entry.get("size"):
        raise SnapshotError(f"快照证据被改写：{name}")
    if "line_count" in entry:
        try:
            count = len(data.decode("utf-8").splitlines())
        except UnicodeDecodeError:
            count = None
        if count != entry["line_count"]:
            raise SnapshotError(f"快照行数元数据不匹配：{name}")
    return path


def artifact_error(snapshot: dict, item: dict) -> str | None:
    name = item.get("path")
    if not isinstance(name, str):
        return "证据缺少 path"
    source = Path(name)
    if source.is_absolute():
        source = source.resolve()
        name = str(source)
    if source.is_absolute() and source.is_relative_to(Path(snapshot["repository"])):
        name = source.relative_to(snapshot["repository"]).as_posix()
    target = snapshot["files"].get(name)
    attachment = snapshot.get("materials", {}).get(name)
    # Choose the origin before checking line/hash: a mismatched proof must not
    # fall through to the other version just because their logical paths match.
    entry = (target or attachment) if item.get("kind") == "source" else (attachment or target)
    if entry is None:
        return f"证据未被纳入本次快照：{name}；外部/运行制品请 prepare --artifact"
    if item.get("sha256") is not None and item["sha256"] != entry["sha256"]:
        return f"证据 sha256 与快照不匹配：{name}"
    line = item.get("line")
    if line is not None and (type(line) is not int or line < 1 or entry["line_count"] is None or line > entry["line_count"]):
        return f"证据 line 不存在：{name}"
    if item.get("kind") == "source" and (line is None or entry["line_count"] is None):
        return "source evidence 必须定位快照中的有效行号"
    return None
