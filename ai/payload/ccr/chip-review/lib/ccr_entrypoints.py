"""CCR launchers, Linux installation and isolated compiler runtime."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys

from ccr_mcp_version import MCP_VERSION, PYSLANG_MCP_VERSION, verify_compiler_wheels
from skill_runtime import bundled, ensure_runtime, SkillRuntimeError

class UserError(RuntimeError):
    pass


COMMANDS = ("chip-review", "svn-chip-review", "pyslang-mcp-isolated", "setup-isolated-pyslang-mcp", "start-native-review", "prepare-native-review")


def read_env_file() -> None:
    path = Path(os.environ.get("CCR_ENV_FILE", str(Path.home() / ".ccr.env")))
    if not path.is_file():
        return
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            raise UserError(f"{path}:{number}: use KEY=value")
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if not key.replace("_", "a").isalnum() or key[:1].isdigit():
            raise UserError(f"{path}:{number}: invalid variable name")
        if value[:1] in ("'", '"'):
            if len(value) < 2 or value[-1] != value[0]:
                raise UserError(f"{path}:{number}: unclosed quote")
            value = value[1:-1]
        if any(token in value for token in ("`", "$(", "${")):
            raise UserError(f"{path}:{number}: shell expansion is not supported")
        os.environ.setdefault(key, value)


def run(args: list[str]) -> None:
    try:
        subprocess.run(args, check=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise UserError(f"Command failed: {args[0]}: {exc}") from exc


def verify_bundle(root: Path) -> None:
    sums = root / "SHA256SUMS"
    if not sums.is_file():
        raise UserError("Missing SHA256SUMS; install from a built CCR release")
    for line in sums.read_text(encoding="utf-8").splitlines():
        digest, name = line.split("  ", 1)
        path = root / name
        if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
            raise UserError(f"Invalid checksum path: {name}")
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise UserError(f"Checksum verification failed: {name}")


def install(root: Path, args: list[str]) -> None:
    if args:
        raise UserError("Use CCR_INSTALL_DIR / CCR_SKILL_INSTALL_DIR for installation settings")
    if platform.system() != "Linux" or platform.machine() not in {"x86_64", "aarch64", "arm64"}:
        raise UserError("Release installation supports Linux x86_64 and arm64")
    verify_bundle(root)
    destination = Path(os.environ.get("CCR_INSTALL_DIR", str(Path.home() / ".local/bin"))).expanduser().resolve()
    support = destination / "ccr-runtime"
    if support == root.resolve():
        raise UserError("Installation destination must differ from the source release")
    destination.mkdir(parents=True, exist_ok=True)
    # Preserve an existing isolated MCP runtime on reinstallation.
    copied=("bin", "lib", "vendor", "plugins", "skills")
    for name in copied:
        shutil.copytree(root / name, support / name, dirs_exist_ok=True,
            ignore=shutil.ignore_patterns('__pycache__','*.pyc','*.pyo','.DS_Store','._*','__MACOSX','.local-test'))
    shutil.copy2(root / "SHA256SUMS", support / "RELEASE_SHA256SUMS")
    installed_sums=[line for line in (root/'SHA256SUMS').read_text(encoding='utf-8').splitlines()
                    if line.split('  ',1)[1].split('/',1)[0] in copied]
    (support/'SHA256SUMS').write_text('\n'.join(installed_sums)+'\n',encoding='utf-8')
    if (root/'MANIFEST.txt').is_file():shutil.copy2(root/'MANIFEST.txt',support/'MANIFEST.txt')
    for name in COMMANDS:
        target = destination / name
        if target.exists() and not target.is_symlink():
            raise UserError(f"Existing unrelated executable: {target}")
        target.unlink(missing_ok=True)
        target.symlink_to(Path("ccr-runtime/bin") / name)
    if os.environ.get("CCR_INSTALL_SKILL", "true") not in {"true", "false"}:
        raise UserError("CCR_INSTALL_SKILL must be true or false")
    if os.environ.get("CCR_INSTALL_SKILL", "true") == "true":
        config = Path(os.environ.get("CCR_OPENCODE_CONFIG_DIR", str(Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "opencode")))
        skills = Path(os.environ.get("CCR_SKILL_INSTALL_DIR", str(config / "opencode_skills"))).expanduser()
        shutil.copytree(root / "skills/chip-review", skills / "chip-review", dirs_exist_ok=True)
        print(f"Installed Skill: {skills / 'chip-review'}")
    print(f"Installed CCR: {destination}\nRun setup-isolated-pyslang-mcp once with Python 3.12")
    print(f"Native gate adapters: {support/'plugins/ccr-native-gate'} (not auto-registered; native workflow acceptance remains pending)")


def pyslang(root: Path, args: list[str]) -> None:
    is_skill = bundled(root)
    runtime = (ensure_runtime(root) if is_skill else
               Path(os.environ.get("CCR_PYSLANG_PYTHON_RUNTIME", str(root / "runtime/pyslang-mcp/.venv/bin/python"))))
    if not runtime.is_file():
        raise UserError("Missing isolated pyslang runtime; run setup-isolated-pyslang-mcp")
    env = os.environ.copy()
    uvm = Path(env.get("PYSLANG_MCP_UVM_ROOT", str(root / "vendor/uvm-1.1d")))
    if (uvm / "src/uvm_pkg.sv").is_file():
        env["PYSLANG_MCP_UVM_ROOT"] = str(uvm)
    glibc = env.get("CCR_PYSLANG_GLIBC_ROOT")
    flags = ["-I", "-B"] if is_skill else []
    if platform.system() == "Linux" and platform.machine() == "x86_64" and glibc:
        base = Path(glibc)
        loader = next((base / part for part in ("lib64/ld-linux-x86-64.so.2", "lib/ld-linux-x86-64.so.2") if (base / part).is_file()), None)
        if loader is None:
            raise UserError(f"Missing x86_64 loader under CCR_PYSLANG_GLIBC_ROOT: {glibc}")
        env.pop("LD_PRELOAD", None)
        paths = [str(base / "lib64"), str(base / "lib")]
        if env.get("LD_LIBRARY_PATH"):
            paths.append(env["LD_LIBRARY_PATH"])
        os.execve(str(loader), [str(loader), "--library-path", ":".join(paths), str(runtime), *flags, str(root / "lib/ccr_mcp_version.py"), *args], env)
    os.execve(str(runtime), [str(runtime), *flags, str(root / "lib/ccr_mcp_version.py"), *args], env)


def setup(root: Path, args: list[str]) -> None:
    if args:
        raise UserError("setup-isolated-pyslang-mcp takes no arguments")
    if platform.system() != "Linux" or platform.machine() not in {"x86_64", "aarch64", "arm64"}:
        raise UserError("Bundled MCP wheels support Linux x86_64 and arm64")
    tag = "linux-x86_64" if platform.machine() == "x86_64" else "linux-aarch64"
    wheelhouse = root / "vendor/pyslang-mcp-wheelhouse" / tag
    try:
        compiler_wheels = [str(wheelhouse / name) for name in verify_compiler_wheels(wheelhouse)]
    except ValueError as exc:
        raise UserError(str(exc)) from exc
    python = os.environ.get("CCR_PYSLANG_PYTHON") or os.environ.get("CCR_PYTHON") or sys.executable
    version = subprocess.run([python, "-c", "import sys; print(sys.version_info[:2])"], text=True, capture_output=True)
    if version.returncode or "(3, 12)" not in version.stdout:
        raise UserError("Bundled pyslang wheels require Python 3.12")
    venv = root / "runtime/pyslang-mcp/.venv"
    if venv.exists():
        raise UserError(f"Runtime already exists: {venv}; use it or select a fresh CCR installation")
    venv.parent.mkdir(parents=True, exist_ok=True)
    run([python, "-m", "venv", str(venv)])
    run([str(venv / "bin/python"), "-m", "pip", "install", "--no-index", "--find-links", str(wheelhouse),
         *compiler_wheels, f"pyslang-mcp=={PYSLANG_MCP_VERSION}", f"mcp=={MCP_VERSION}"])
    run([sys.executable, str(root / "bin/pyslang-mcp-isolated"), "--help"])
    print(f"Installed isolated MCP runtime: {venv}")


def dispatch(root: Path, tool: str, args: list[str]) -> None:
    if tool == "prepare-native-review":
        from native_preparation import main as prepare
        raise SystemExit(prepare(args))
    if tool == "start-native-review":
        from native_review_launch import main as launch
        raise SystemExit(launch(args))
    if tool == "install-ccr":
        return install(root, args)
    if tool == "pyslang-mcp-isolated":
        return pyslang(root, args)
    if tool == "setup-isolated-pyslang-mcp":
        return setup(root, args)
    if tool == "svn-chip-review":
        repo = args.pop(0) if args and not args[0].startswith("-") else "."
        if not any(item in {"--help", "-h"} for item in args) and not (Path(repo) / ".svn").is_dir():
            raise UserError(f"Expected SVN working copy root: {repo}")
        args = ["prepare", "--repo", repo, "--vcs", "svn", *args]
        if "--scenario" in args:
            scenario = args[args.index("--scenario") + 1]
            from chip_review import SCENARIOS
            if SCENARIOS.get(scenario, {}).get("scope") == "diff" and "--from" not in args:
                args += ["--from", "BASE"]
        if "--to" not in args:
            args += ["--to", "WORKING"]
    elif tool != "chip-review":
        raise UserError(f"Unknown CCR command: {tool}")
    os.environ.setdefault("CHIP_REVIEW_MCP_SERVER", str(root / "bin/pyslang-mcp-isolated"))
    os.execv(sys.executable, [sys.executable, "-B", str(root / "lib/chip_review.py"), *args])


def main(entry: str, tool: str) -> None:
    try:
        root = Path(entry).resolve().parent.parent
        if not bundled(root):
            read_env_file()
        python = os.environ.get("CCR_PYTHON")
        if python and Path(python).expanduser().resolve() != Path(sys.executable).resolve():
            os.execv(str(Path(python).expanduser()), [python, entry, *sys.argv[1:]])
        if sys.version_info[:2] < (3, 12):
            raise UserError("Python 3.12 or newer required; configure CCR_PYTHON")
        dispatch(root, tool, sys.argv[1:])
    except (UserError, SkillRuntimeError, OSError) as exc:
        print(f"CCR: {exc}", file=sys.stderr)
        raise SystemExit(2)
