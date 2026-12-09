#!/usr/bin/env python3
"""Build, package, or reconstruct the CentOS 7 development environment."""
import argparse
import hashlib
import json
from pathlib import Path
import platform
import sys
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request
import components


FONT = "JetBrainsMono-3.4.0.tar.xz"
FONT_URL = "https://github.com/ryanoasis/nerd-fonts/releases/download/v3.4.0/JetBrainsMono.tar.xz"
FONT_SHA = "ef552a3e638f25125c6ad4c51176a6adcdce295ab1d2ffacf0db060caf8c1582"
FONT_FILES = {"OFL.txt"} | {
    f"JetBrainsMonoNLNerdFontMono-{style}.ttf" for style in ("Regular", "Bold", "Italic", "BoldItalic")
}
ROOT = Path(__file__).resolve().parent


def digest(path, algorithm="sha256"):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, algorithm).hexdigest()


def cached(cache, name, expected, *, source=None, url=None, algorithm="sha256"):
    destination = cache / name
    if destination.exists() and digest(destination, algorithm) == expected:
        print(f"Using cached {name}", flush=True)
        return destination
    if not source and not url:
        raise ValueError(f"missing or invalid cached artifact: {destination}")
    with tempfile.TemporaryDirectory(dir=cache) as temp:
        staged = Path(temp) / name
        if source:
            shutil.copyfile(source, staged)
        else:
            print(f"Downloading {name}", flush=True)
            with urllib.request.urlopen(url, timeout=60) as response, staged.open("wb") as output:
                shutil.copyfileobj(response, output)
        if digest(staged, algorithm) != expected:
            raise ValueError(f"checksum mismatch: {name}")
        staged.replace(destination)
    return destination


def files(root):
    entries = {}
    for path in sorted(root.rglob("*")):
        name = path.relative_to(root).as_posix()
        if path.is_symlink():
            link = path.readlink()
            if link.is_absolute() or not (path.parent / link).resolve().is_relative_to(root.resolve()):
                raise ValueError(f"symlink leaves the release: {name}")
            entries[name] = ["link", str(link)]
        elif path.is_file():
            mode = path.stat().st_mode & 0o777
            if platform.system() == "Windows":
                mode = 0o755 if name == "install.sh" else 0o644
            entries[name] = [digest(path), mode]
        elif not path.is_dir():
            raise ValueError(f"unsupported release entry: {name}")
    return entries


def verify(root):
    expected = {}
    for line in (root / "SHA256SUMS").read_text().splitlines():
        checksum, name = line.split("  ", 1)
        if name in expected:
            raise ValueError(f"duplicate checksum entry: {name}")
        expected[name] = checksum
    actual = files(root)
    if expected != {
        name: entry[0] if entry[0] != "link" else digest(root / name)
        for name, entry in actual.items() if name != "SHA256SUMS" and (root / name).is_file()
    }:
        raise ValueError(f"release checksums differ: {root}")
    return actual


def update_checksums(root):
    lines = []
    for path in sorted(root.rglob("*")):
        if path != root / "SHA256SUMS" and path.is_file():
            lines.append(f"{digest(path)}  {path.relative_to(root).as_posix()}\n")
    (root / "SHA256SUMS").write_text("".join(lines))


def require_new(path):
    if path.exists() or path.is_symlink():
        raise FileExistsError(path)
    path.parent.mkdir(parents=True, exist_ok=True)


def build(args):
    args.portable = args.portable or platform.system() != "Linux" or platform.machine() != "x86_64"
    if args.portable and sys.version_info < (3, 14):
        raise ValueError("native Windows and portable builds require Python 3.14 or newer")
    if args.portable and args.ai != ROOT / "ai":
        raise ValueError("portable builds use the AI addon committed in the checkout")
    require_new(args.output)
    args.cache.mkdir(parents=True, exist_ok=True)
    font = cached(args.cache, FONT, FONT_SHA, url=None if args.offline else FONT_URL)
    with tempfile.TemporaryDirectory(dir=args.output.parent) as temp:
        work = Path(temp)
        release = work / "release"
        if args.portable:
            import portable
            portable.assemble(args, release, cached, digest)
            portable.addon(release / "ai-addon.tar.gz", ROOT)
        else:
            components.assemble(args, work, release, cached, digest)
        (release / "install.sh").write_text((ROOT / "install.sh").read_text(encoding="utf-8"),
                                            encoding="utf-8", newline="\n")
        (release / "install.sh").chmod(0o755)
        shutil.copy2(ROOT / "PYTHON-LSP.md", release / "PYTHON-LSP.md")
        if not args.portable:
            addon = release / "ai-addon"
            addon.mkdir()
            for name in ("install.sh", "loader.lua", "README.md", "SHA256SUMS"):
                shutil.copy2(args.ai / name, addon / name)
            shutil.copytree(args.ai / "payload", addon / "payload", symlinks=True)
            verify(addon)
        fonts = release / "fonts"
        fonts.mkdir()
        with tarfile.open(font, "r:xz") as archive:
            wanted = {Path(item.name).name: item for item in archive if item.isfile()
                      and Path(item.name).name in FONT_FILES}
            if wanted.keys() != FONT_FILES:
                raise ValueError("official font archive lacks one or more required files")
            for name, item in wanted.items():
                with archive.extractfile(item) as source, (fonts / name).open("wb") as target:
                    shutil.copyfileobj(source, target)
        shutil.copy2(ROOT / "DEPLOY.md", release / "README.md")
        update_checksums(release)
        verify(release)
        release.rename(args.output)
    print(f"Built {args.output}")


def pack(args):
    if args.output.is_relative_to(args.release) or (args.base and args.output.is_relative_to(args.base)):
        raise ValueError("write the package outside its input build directories")
    require_new(args.output)
    sidecar = args.output.with_name(args.output.name + ".sha256")
    require_new(sidecar)
    current = verify(args.release)

    def portable_modes(member):
        if platform.system() == "Windows":
            if member.isdir():
                member.mode = 0o755
            elif member.isfile():
                member.mode = 0o755 if member.name.endswith("/install.sh") else 0o644
        return member

    with tempfile.TemporaryDirectory(dir=args.output.parent) as temp:
        work = Path(temp)
        archive_path = work / args.output.name
        with tarfile.open(archive_path, "w:gz", compresslevel=3) as archive:
            if args.base is None:
                archive.add(args.release, arcname="centos7-dev-complete", filter=portable_modes)
            else:
                old = verify(args.base)
                changed = sorted(name for name, entry in current.items() if old.get(name) != entry)
                manifest = {"format": 1, "base": old, "target": current}
                delta = work / "delta.json"
                delta.write_text(json.dumps(manifest, separators=(",", ":")))
                archive.add(delta, arcname="delta.json")
                for name in changed:
                    archive.add(args.release / name, arcname=f"changed/{name}", filter=portable_modes)
                print(f"{len(changed)} changed; {len(old.keys() - current.keys())} removed")
        checksum = digest(archive_path)
        archive_path.rename(args.output)
        sidecar.write_text(f"{checksum}  {args.output.name}\n")
    print(f"Packed {args.output}")


def apply(args):
    if args.output.is_relative_to(args.base):
        raise ValueError("write the reconstructed tree outside the base build directory")
    require_new(args.output)
    baseline = verify(args.base)
    with tempfile.TemporaryDirectory(dir=args.output.parent) as temp:
        work = Path(temp)
        with tarfile.open(args.delta, "r:gz") as archive:
            archive.extractall(work, filter="data")
        manifest = json.loads((work / "delta.json").read_text())
        if manifest["format"] != 1 or baseline != manifest["base"]:
            raise ValueError("delta does not match the specified base build")
        target = manifest["target"]
        changed = {name: entry for name, entry in target.items() if baseline.get(name) != entry}
        additions = work / "changed"
        if (files(additions) if additions.exists() else {}) != changed:
            raise ValueError("delta contents do not match the target manifest")
        result = work / "release"
        shutil.copytree(args.base, result, symlinks=True)
        for name in (baseline.keys() - target.keys()) | (baseline.keys() & changed.keys()):
            (result / name).unlink()
        for folder in sorted(result.rglob("*"), reverse=True):
            if not folder.is_symlink() and folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()
        for name in changed:
            path = result / name
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(additions / name, path, follow_symlinks=False)
        if verify(result) != target:
            raise ValueError("reconstructed release differs from target")
        result.rename(args.output)
    print(f"Reconstructed {args.output}")


def path(value):
    return Path(value).resolve()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    builder = commands.add_parser("build")
    builder.add_argument("output", type=path)
    builder.add_argument("--ai", type=path, default=ROOT / "ai")
    builder.add_argument("--portable", action="store_true", help="assemble without running Linux executables")
    fetcher = commands.add_parser("fetch")
    for command in (builder, fetcher):
        command.add_argument("--cache", type=path, default=ROOT / ".cache")
        command.add_argument("--offline", action="store_true")
    packer = commands.add_parser("pack")
    packer.add_argument("release", type=path)
    packer.add_argument("output", type=path)
    packer.add_argument("--base", type=path)
    unpacker = commands.add_parser("apply")
    unpacker.add_argument("base", type=path)
    unpacker.add_argument("delta", type=path)
    unpacker.add_argument("output", type=path)
    args = parser.parse_args()
    try:
        if args.command == "fetch":
            args.portable = platform.system() != "Linux" or platform.machine() != "x86_64"
            args.cache.mkdir(parents=True, exist_ok=True)
            cached(args.cache, FONT, FONT_SHA, url=None if args.offline else FONT_URL)
            components.collect(args, cached, digest)
        else:
            {"build": build, "pack": pack, "apply": apply}[args.command](args)
    except (OSError, ValueError, KeyError, tarfile.TarError, subprocess.SubprocessError) as error:
        parser.exit(1, f"{error}\n")
