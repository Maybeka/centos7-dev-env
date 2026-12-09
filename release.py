#!/usr/bin/env python3
"""Build, package, or reconstruct the CentOS 7 development environment."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import tarfile
import tempfile
import urllib.request


BASELINE = "centos7-dev-complete-r3-sv-ad3921ba-slang-b30d0c7-ty1.1.0-public.tar"
BASELINE_SHA = "0827260f449e98e3e54678d07afaa7c8587d9b4118648a615143eedd6dc77459"
FONT = "JetBrainsMono-3.4.0.tar.xz"
FONT_URL = "https://github.com/ryanoasis/nerd-fonts/releases/download/v3.4.0/JetBrainsMono.tar.xz"
FONT_SHA = "ef552a3e638f25125c6ad4c51176a6adcdce295ab1d2ffacf0db060caf8c1582"
FONT_FILES = {"OFL.txt"} | {
    f"JetBrainsMonoNLNerdFontMono-{style}.ttf" for style in ("Regular", "Bold", "Italic", "BoldItalic")
}
ROOT = Path(__file__).resolve().parent


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def cached(cache, name, expected, *, source=None, url=None):
    destination = cache / name
    if destination.exists() and digest(destination) == expected:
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
        if digest(staged) != expected:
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
            entries[name] = [digest(path), path.stat().st_mode & 0o777]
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
    require_new(args.output)
    args.cache.mkdir(parents=True, exist_ok=True)
    baseline_url = None if args.offline else args.baseline_url or os.environ.get("CENTOS7_BASELINE_URL")
    if baseline_url and not baseline_url.startswith(("https://", "http://")):
        raise ValueError("--baseline-url must be an HTTP or HTTPS URL")
    if not (args.cache / BASELINE).is_file() and not (args.baseline or baseline_url):
        raise ValueError("configure --baseline-url or CENTOS7_BASELINE_URL, or seed the cache with --baseline")
    base = cached(args.cache, BASELINE, BASELINE_SHA, source=args.baseline, url=baseline_url)
    font = cached(args.cache, FONT, FONT_SHA, url=None if args.offline else FONT_URL)
    # Copy only the released addon, excluding Git metadata and local files.
    with tempfile.TemporaryDirectory(dir=args.output.parent) as temp:
        work = Path(temp)
        with tarfile.open(base) as archive:
            archive.extractall(work, filter="data")
        release = work / BASELINE.removesuffix(".tar")
        verify(release)
        addon = release / "ai-addon"
        addon.mkdir()
        for name in ("install.sh", "loader.lua", "README.md", "SHA256SUMS"):
            shutil.copy2(args.ai / name, addon / name)
        shutil.copytree(args.ai / "payload", addon / "payload", symlinks=True)
        verify(addon)
        fonts = release / "fonts"
        for path in fonts.glob("*.ttf"):
            path.unlink()
        with tarfile.open(font, "r:xz") as archive:
            wanted = {Path(item.name).name: item for item in archive if item.isfile()
                      and Path(item.name).name in FONT_FILES}
            if wanted.keys() != FONT_FILES:
                raise ValueError("official font archive lacks one or more required files")
            for name, item in wanted.items():
                with archive.extractfile(item) as source, (fonts / name).open("wb") as target:
                    shutil.copyfileobj(source, target)
        installer = release / "install.sh"
        source = installer.read_text()
        anchor = 'font_dir="$HOME/.local/share/fonts/centos7-dev-jetbrains-mono-nf-3.4.0"'
        if source.count(anchor) != 1:
            raise ValueError("unexpected baseline installer")
        source = source.replace(anchor,
            'bash "$bundle/ai-addon/install.sh" "$release/centos7-lazyvim"\n\n'
            'font_dir="$HOME/.local/share/fonts/centos7-dev-jetbrains-mono-nl-nf-3.4.0"')
        source = source.replace("JetBrainsMono Nerd Font Mono", "JetBrainsMonoNL Nerd Font Mono")
        source = source.replace("replace_nvim=false", "replace_nvim=false\nset_terminal_font=false", 1)
        source = source.replace("        --replace-nvim) replace_nvim=true ;;",
            "        --replace-nvim) replace_nvim=true ;;\n        --set-terminal-font) set_terminal_font=true ;;", 1)
        source = source.replace("[--replace-nvim]", "[--replace-nvim] [--set-terminal-font]", 1)
        source = source.replace('if [[ -n ${DBUS_SESSION_BUS_ADDRESS:-} ]]',
                                'if "$set_terminal_font" && [[ -n ${DBUS_SESSION_BUS_ADDRESS:-} ]]', 1)
        installer.write_text(source)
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
    with tempfile.TemporaryDirectory(dir=args.output.parent) as temp:
        work = Path(temp)
        archive_path = work / args.output.name
        with tarfile.open(archive_path, "w:gz", compresslevel=3) as archive:
            if args.base is None:
                archive.add(args.release, arcname="centos7-dev-complete")
            else:
                old = verify(args.base)
                changed = sorted(name for name, entry in current.items() if old.get(name) != entry)
                manifest = {"format": 1, "base": old, "target": current}
                delta = work / "delta.json"
                delta.write_text(json.dumps(manifest, separators=(",", ":")))
                archive.add(delta, arcname="delta.json")
                for name in changed:
                    archive.add(args.release / name, arcname=f"changed/{name}")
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
    builder.add_argument("--cache", type=path, default=ROOT / ".cache")
    sources = builder.add_mutually_exclusive_group()
    sources.add_argument("--baseline", type=path, help="seed the cache from a local baseline archive")
    sources.add_argument("--baseline-url", help="download URL for the pinned baseline archive")
    builder.add_argument("--ai", type=path, default=ROOT / "ai")
    builder.add_argument("--offline", action="store_true")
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
        {"build": build, "pack": pack, "apply": apply}[args.command](args)
    except (OSError, ValueError, KeyError, tarfile.TarError) as error:
        parser.exit(1, f"{error}\n")
