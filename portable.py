"""Assemble Linux archives without running target executables (Python 3.14+)."""
from contextlib import contextmanager
from copy import copy
import gzip
import io
import json
from pathlib import PurePosixPath
import shutil
import posixpath
import subprocess
import tarfile
import zipfile

import components


ARCHIVE_TIME = 1700000000
TOOLS = "centos7-editor-tools"
PROFILE = "centos7-lazyvim"
RELOCATOR = '''#!/usr/bin/env python3
import json
from pathlib import Path
import shutil
import tempfile
from conda_pack.prefixes import update_prefix

root = Path(__file__).resolve().parent.parent
for name, placeholder, mode in json.loads((root / "conda-prefixes.json").read_text()):
    path = root / name
    if path.is_symlink():
        raise ValueError(f"cannot relocate a symbolic link: {name}")
    permissions = path.stat().st_mode & 0o777
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
    try:
        shutil.copy2(path, temporary)
        temporary.chmod(permissions | 0o200)
        update_prefix(str(temporary), str(root), placeholder, mode)
        temporary.chmod(permissions)
        # The interpreter and its shared libraries can be mapped by this process.
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
'''


@contextmanager
def output_archive(path):
    with path.open("wb") as raw, gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as zipped:
        with tarfile.open(fileobj=zipped, mode="w|") as sink:
            yield sink


def add_text(sink, name, text, mode=0o644):
    raw = text.encode("utf-8")
    member = tarfile.TarInfo(name)
    member.size, member.mode, member.mtime = len(raw), mode, ARCHIVE_TIME
    sink.addfile(member, io.BytesIO(raw))


def checked_path(name):
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts or "\\" in name:
        raise ValueError(f"invalid archive path: {name}")
    return path.as_posix()


def copy_members(source, sink, rename, *, root=None, exclude=frozenset(), executable=frozenset()):
    for original in source:
        old = checked_path(original.name)
        if old in exclude:
            continue
        if not (original.isfile() or original.isdir() or original.issym() or original.islnk()):
            raise ValueError(f"unsupported archive entry: {old}")
        member = copy(original)
        member.pax_headers = {}
        member.name = checked_path(rename(old))
        if member.islnk():
            member.linkname = checked_path(rename(checked_path(member.linkname)))
        elif member.issym():
            link = member.linkname
            target = posixpath.normpath(posixpath.join(posixpath.dirname(member.name), link))
            if link.startswith("/") or "\\" in link or (
                root and not (target == root or target.startswith(root + "/"))
            ):
                raise ValueError(f"archive symlink leaves {root}: {old}")
        if member.isfile() and member.name in executable:
            member.mode |= 0o111
        member.uid = member.gid = 0
        member.mtime = ARCHIVE_TIME
        member.uname = member.gname = ""
        sink.addfile(member, source.extractfile(original) if member.isfile() else None)
        yield old, member


@contextmanager
def conda_stream(package, kind):
    try:
        from compression.zstd import ZstdFile
    except ImportError as error:
        raise ValueError("portable assembly requires Python 3.14 or newer") from error
    with zipfile.ZipFile(package) as outer:
        name, = (name for name in outer.namelist() if name.startswith(kind + "-") and name.endswith(".tar.zst"))
        with outer.open(name) as blob, ZstdFile(blob) as data, tarfile.open(fileobj=data, mode="r|") as archive:
            yield archive


def conda_metadata(package):
    found = {}
    with conda_stream(package, "info") as archive:
        for member in archive:
            if member.name in {"info/paths.json", "info/link.json"}:
                found[member.name] = json.load(archive.extractfile(member))
    return found["info/paths.json"]["paths"], found.get("info/link.json", {}).get("noarch", {})


def python_entry(script_target):
    module, function = script_target.split(":", 1)
    return f"#!/opt/centos7-env/bin/python\nfrom {module} import {function}\nraise SystemExit({function}())\n"


def conda_environment(packages, sink):
    relocations = {}
    for package in packages:
        paths, noarch = conda_metadata(package)
        if any(path["_path"].endswith(("-post-link.sh", "-pre-link.sh")) for path in paths):
            raise ValueError(f"package needs an unsupported install hook: {package.name}")

        def rename(name):
            if noarch.get("type") == "python":
                if name == "site-packages" or name.startswith("site-packages/"):
                    name = "lib/python3.12/" + name
                elif name == "python-scripts" or name.startswith("python-scripts/"):
                    name = "bin" + name.removeprefix("python-scripts")
            return TOOLS + "/" + name

        with conda_stream(package, "pkg") as archive:
            for _ in copy_members(archive, sink, rename, root=TOOLS):
                pass
        for path in paths:
            if placeholder := path.get("prefix_placeholder"):
                relative = rename(path["_path"]).removeprefix(TOOLS + "/")
                relocations[relative] = [placeholder, path["file_mode"]]
        for entry in noarch.get("entry_points", []):
            name, target = (part.strip() for part in entry.split("=", 1))
            relative = "bin/" + checked_path(name)
            add_text(sink, TOOLS + "/" + relative, python_entry(target), 0o755)
            relocations[relative] = ["/opt/centos7-env", "text"]
    return relocations


def npm_environment(sink, cache):
    npm_root = TOOLS + "/editor-js"
    lock = components.lock_json("package-lock.json")
    bins = {}
    for name in ("package.json", "package-lock.json"):
        add_text(sink, npm_root + "/" + name, (components.LOCKS / name).read_text())
    for folder, item in lock["packages"].items():
        if not folder or not item.get("resolved") or (item.get("os") and "linux" not in item["os"]):
            continue
        if item.get("hasInstallScript"):
            raise ValueError(f"npm dependency requires an install script: {folder}")
        destination = npm_root + "/" + checked_path(folder)
        package = cache / "npm" / components.npm_artifact_name(item)
        prefix = None
        with tarfile.open(package, "r:gz") as source:
            config = next((member for member in source if member.name.count("/") == 1
                           and member.name.endswith("/package.json") and member.isfile()), None)
            if config:
                prefix = config.name.split("/")[0]
                metadata = json.load(source.extractfile(config))
            else:
                raise ValueError(f"npm dependency lacks package metadata: {folder}")
        def rename(name):
            if name == prefix:
                return destination
            if not name.startswith(prefix + "/"):
                raise ValueError(f"npm package has unexpected path: {name}")
            return destination + "/" + name[len(prefix) + 1:]
        executable = metadata.get("bin") or {}
        if isinstance(executable, str):
            executable = {metadata["name"].rsplit("/", 1)[-1]: executable}
        bin_paths = {posixpath.normpath(posixpath.join(destination, item)) for item in executable.values()}
        paths = {}
        with tarfile.open(package, "r:gz") as source:
            for _old, member in copy_members(source, sink, rename, root=destination, executable=bin_paths):
                if member.isfile():
                    paths[member.name] = member.mode
        bin_dir = npm_root + "/" + folder.rsplit("/node_modules/", 1)[0] + "/node_modules/.bin" \
            if "/node_modules/" in folder else npm_root + "/node_modules/.bin"
        for binary, target in executable.items():
            source = posixpath.normpath(posixpath.join(destination, target))
            if source not in paths or not paths[source] & 0o111:
                raise ValueError(f"missing executable npm entry point: {folder}/{target}")
            link = bin_dir + "/" + checked_path(binary)
            bins.setdefault(link, posixpath.relpath(source, bin_dir))
    for name, link in sorted(bins.items()):
        member = tarfile.TarInfo(name)
        member.type, member.linkname, member.mode = tarfile.SYMTYPE, link, 0o777
        member.mtime = ARCHIVE_TIME
        sink.addfile(member)


def editor_tools(cache, packages, output):
    with output_archive(output) as sink:
        relocations = conda_environment(packages, sink)
        npm_environment(sink, cache)
        with tarfile.open(components.VENDOR / "editor-tools-custom.tar.gz") as source:
            for _ in copy_members(source, sink, lambda name: name, root=TOOLS):
                pass
        add_text(sink, TOOLS + "/conda-prefixes.json",
                 json.dumps([[name, *entry] for name, entry in sorted(relocations.items())]))
        add_text(sink, TOOLS + "/bin/conda-unpack", RELOCATOR, 0o755)


def lazyvim(cache, plugins, output):
    with output_archive(output) as sink:
        with tarfile.open(components.VENDOR / "lazyvim-profile-custom.tar.gz") as source:
            for _ in copy_members(source, sink, lambda name: name, root=PROFILE):
                pass
        with tarfile.open(cache / "public/ty-x86_64-linux-musl-1.1.0.tar.gz") as source:
            member = source.getmember("ty-x86_64-unknown-linux-musl/ty")
            entry = copy(member)
            entry.name = PROFILE + "/bin/ty"
            sink.addfile(entry, source.extractfile(member))
        for name, record in components.lock_json("plugins.json").items():
            destination = f"{PROFILE}/lazy/{name}"
            with subprocess.Popen(["git", "-C", str(plugins[name]), "archive", record["commit"]],
                                  stdout=subprocess.PIPE) as process:
                with tarfile.open(fileobj=process.stdout, mode="r|") as source:
                    for _ in copy_members(source, sink, lambda item: f"{destination}/{item}", root=destination):
                        pass
                if process.wait():
                    raise ValueError(f"could not materialize {name}")


def assemble(args, release, cached, digest):
    packages, _npm, plugins = components.collect(args, cached, digest)
    payload = release / "payload"
    payload.mkdir(parents=True)
    shutil.copy2(args.cache / "public/nvim-linux-x86_64-0.12.7.tar.gz",
                 payload / "centos7-dev-neovim-v0.12.7-x86_64.tar.gz")
    rime, = components.VENDOR.glob("*dev-rime*")
    shutil.copy2(rime, payload / rime.name)
    lazyvim(args.cache, plugins, payload / "centos7-dev-lazyvim-profile-acceptance-r3.tar.gz")
    editor_tools(args.cache, packages, payload / "centos7-dev-editor-tools-x86_64-no-nim-sv-ad3921ba.tar.gz")
    project, = components.VENDOR.glob("*project-acceptance*")
    replacements = {
        f"centos7-dev/modules/{module}/bundle.sha256": digest(next(payload.glob(pattern))) + "\n"
        for module, pattern in (("neovim", "*dev-neovim*"),
                                ("editor-tools", "*editor-tools*"), ("rime", "*dev-rime*"))
    }
    with tarfile.open(project) as source, output_archive(payload / project.name) as sink:
        for _ in copy_members(source, sink, lambda name: name, root="centos7-dev",
                              exclude=replacements):
            pass
        for name, content in replacements.items():
            add_text(sink, name, content)


def addon(output, root):
    if subprocess.check_output(["git", "-C", str(root), "status", "--porcelain",
                                "--untracked-files=no", "--", "ai"], text=True):
        raise ValueError("commit local AI changes before building the portable distribution")
    # git archive retains Unix modes and symlinks even with core.symlinks=false.
    with subprocess.Popen(["git", "-C", str(root), "archive", "HEAD", "ai"], stdout=subprocess.PIPE) as process:
        with tarfile.open(fileobj=process.stdout, mode="r|") as source, output_archive(output) as sink:
            for _ in copy_members(source, sink, lambda name: name, root="ai"):
                pass
        if process.wait():
            raise ValueError("could not archive the committed AI addon")
