"""Offline, per-user runtime for the extracted chip-review Skill."""
from __future__ import annotations

import fcntl
import hashlib
import os
from pathlib import Path
import platform
import stat
import subprocess
import sys
import tempfile

from ccr_mcp_version import PYSLANG_MCP_WHEEL, verify_compiler_wheels

MARKER = "SKILL_RUNTIME"


class SkillRuntimeError(RuntimeError):
    pass


def bundled(root: Path) -> bool:
    return (root / MARKER).is_file()


def _call(command: list[str], cwd: Path, *, env: dict[str, str] | None = None) -> str:
    child_env = {k: v for k, v in (os.environ if env is None else env).items()
                 if not k.startswith(("PYTHON", "PIP_"))}
    child_env["PIP_CONFIG_FILE"] = os.devnull
    try:
        result = subprocess.run(command, cwd=cwd, env=child_env, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=180)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise SkillRuntimeError(f"离线 MCP 初始化无法运行 {command[0]}：{error}") from error
    if result.returncode:
        raise SkillRuntimeError(f"离线 MCP 初始化失败 ({result.returncode})：{result.stdout[-2500:]}")
    return result.stdout.strip()


def _private_directory(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise SkillRuntimeError(f"MCP 缓存目录必须由当前用户独占，不能是软链接：{path}")


def _verify_wheels(root: Path, selected: Path, manifest: bytes) -> list[Path]:
    try:
        entries = [line.split("  ", 1) for line in manifest.decode().splitlines()]
        checks = {name: digest for digest, name in entries}
        if len(entries) != len(checks):
            raise ValueError("duplicate manifest entries")
        verify_compiler_wheels(selected)
        wheels = sorted(selected.glob("*.whl"))
        expected = {name for name in checks if Path(name).parent == selected.relative_to(root)}
        if {w.relative_to(root).as_posix() for w in wheels} != expected or not (selected / PYSLANG_MCP_WHEEL).is_file():
            raise ValueError("incomplete or unexpected wheelhouse")
        for wheel in wheels:
            if wheel.is_symlink() or hashlib.sha256(wheel.read_bytes()).hexdigest() != checks[wheel.relative_to(root).as_posix()]:
                raise ValueError(f"wheel hash mismatch: {wheel.name}")
        return wheels
    except (OSError, UnicodeError, ValueError) as error:
        raise SkillRuntimeError(f"包内 MCP 依赖校验失败：{error}") from error


def ensure_runtime(root: Path) -> Path:
    machine = platform.machine()
    arch = {"x86_64": "linux-x86_64", "aarch64": "linux-aarch64", "arm64": "linux-aarch64"}.get(machine)
    if platform.system() != "Linux" or not arch:
        raise SkillRuntimeError("随 Skill 的 MCP 仅支持 Linux x86_64 / arm64")
    approved = os.environ.get("CCR_PYSLANG_PYTHON") or os.environ.get("CCR_PYTHON") or sys.executable
    python = Path(approved).expanduser()
    if not python.is_absolute() or not python.is_file():
        raise SkillRuntimeError("CCR_PYSLANG_PYTHON 必须指向已批准的 Python 3.12 绝对路径")
    version = _call([str(python), "-I", "-B", "-c",
                     "import sys; print('.'.join(map(str,sys.version_info[:3])))"], root)
    if not version.startswith("3.12."):
        raise SkillRuntimeError("MCP 需要已批准的 Python 3.12，请配置 CCR_PYSLANG_PYTHON；普通 CCR 审查无需 MCP")
    base = Path(os.environ.get("CCR_CACHE_DIR") or
                (Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache")) / "chip-review")).expanduser()
    if not base.is_absolute() or base.resolve().is_relative_to(root.resolve()):
        raise SkillRuntimeError("CCR_CACHE_DIR 必须是 Skill 目录外的绝对路径")
    _private_directory(base)
    manifest = (root / "SHA256SUMS").read_bytes()
    runtime_key = hashlib.sha256(b"\0".join([
        manifest, arch.encode(), str(python).encode(), str(python.resolve()).encode(), version.encode(),
        hashlib.sha256(python.read_bytes()).digest()] )).hexdigest()
    target = base / f"mcp-{runtime_key}"
    lock = base / f"{runtime_key}.lock"
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as guard:
        fcntl.flock(guard.fileno(), fcntl.LOCK_EX)
        runtime = target / "venv/bin/python"
        if target.exists() or target.is_symlink():
            _private_directory(target)
            marker = target / "READY"
            if not marker.is_file() or marker.read_text().strip() != runtime_key or not runtime.is_file():
                raise SkillRuntimeError(f"MCP 缓存不完整，请由操作者检查：{target}")
            return runtime
        wheels = _verify_wheels(root, root / "vendor/pyslang-mcp-wheelhouse" / arch, manifest)
        with tempfile.TemporaryDirectory(prefix=".mcp-stage-", dir=base) as directory:
            stage = Path(directory)
            _call([str(python), "-I", "-B", "-m", "venv", str(stage / "venv")], stage)
            new_python = str(stage / "venv/bin/python")
            _call([new_python, "-I", "-B", "-m", "pip", "--isolated", "--disable-pip-version-check",
                   "install", "--no-index", "--no-deps", "--no-cache-dir", *map(str, wheels)], stage)
            _call([new_python, "-I", "-B", "-m", "pip", "--isolated", "--disable-pip-version-check", "check"], stage)
            _call([new_python, "-I", "-B", "-c", "import pyslang, pyslang_mcp, mcp"], stage)
            (stage / "READY").write_text(runtime_key + "\n")
            stage.rename(target)
        return runtime
