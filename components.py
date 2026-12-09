"""Fetch pinned upstream inputs and assemble Linux x86_64 release components."""
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tarfile
from urllib.parse import urlsplit


PUBLIC = {
    "micromamba-2.6.2-1.tar.bz2": (
        "https://conda.anaconda.org/conda-forge/linux-64/micromamba-2.6.2-1.tar.bz2",
        "3e360875eac0d8585b926098ba1450c541ea7bbd3ee142b3d5115659f9f588f8"),
    "nvim-linux-x86_64-0.12.7.tar.gz": (
        "https://github.com/neovim/neovim-releases/releases/download/v0.12.7/nvim-linux-x86_64.tar.gz",
        "aeeee9dd0b151c4be573429083bc7d5f3d3ca65730be92b683b1500df28d3411"),
    "ty-x86_64-linux-musl-1.1.0.tar.gz": (
        "https://releases.astral.sh/github/ty/releases/download/1.1.0/ty-x86_64-unknown-linux-musl.tar.gz",
        "8e509dbf97207fa1cf58641b7ab521e82d94c4577e64c2c2fab78001c5f85a70"),
}
ROOT = Path(__file__).resolve().parent
LOCKS = ROOT / "locks"
VENDOR = ROOT / "vendor"


def lock_json(name):
    return json.loads((LOCKS / name).read_text())


def plugin_checkout(cache, name, record, offline):
    repository = cache / "git" / name
    repository.mkdir(parents=True, exist_ok=True)
    git = ["git", "-C", str(repository)]
    if not (repository / "HEAD").is_file():
        subprocess.run([*git, "init", "--bare", "-q"], check=True)
    commit = record["commit"]
    exists = subprocess.run([*git, "cat-file", "-e", f"{commit}^{{commit}}"],
                            stderr=subprocess.DEVNULL).returncode == 0
    if not exists:
        if offline:
            raise ValueError(f"missing cached Git commit: {name}@{commit}")
        subprocess.run([*git, "fetch", "-q", "--depth", "1",
                        f"https://github.com/{record['repo']}.git", commit], check=True)
        if subprocess.check_output([*git, "rev-parse", "FETCH_HEAD"], text=True).strip() != commit:
            raise ValueError(f"unexpected Git commit for {name}")
    # Keep previous versions reachable across later fetches and git gc.
    subprocess.run([*git, "update-ref", f"refs/heads/cache/{commit}", commit], check=True)
    return repository


def verify_vendor(digest):
    for name, expected in lock_json("custom.json").items():
        archive = VENDOR / name
        if not archive.is_file() or digest(archive) != expected:
            raise ValueError(f"missing or changed bundled artifact: {archive}")


def npm_artifact_name(item):
    _, encoded = item["integrity"].split("-", 1)
    return base64.b64decode(encoded, validate=True).hex() + ".tgz"


def collect(args, cached, digest):

    cache = args.cache
    offline = args.offline
    verify_vendor(digest)
    conda_sources = lock_json("conda.json")
    npm_sources = lock_json("package-lock.json")["packages"]
    plugins = lock_json("plugins.json")
    entries = []
    for name, (url, sha) in PUBLIC.items():
        if getattr(args, "portable", False) and name.startswith("micromamba"):
            continue
        entries.append(("public", name, sha, url, "sha256"))
    for item in conda_sources:
        entries.append(("conda", Path(urlsplit(item["url"]).path).name,
                        item["sha256"], item["url"], "sha256"))
    for item in npm_sources.values():
        if "resolved" not in item or not item.get("integrity"):
            continue
        if item.get("os") and "linux" not in item["os"]:
            continue
        algorithm, encoded = item["integrity"].split("-", 1)
        digest = base64.b64decode(encoded, validate=True).hex()
        entries.append(("npm", npm_artifact_name(item), digest, item["resolved"], algorithm))

    for category in ("public", "conda", "npm"):
        (cache / category).mkdir(parents=True, exist_ok=True)
    def fetch(entry):
        category, name, sha, url, algorithm = entry
        seed = cache / name  # Reuse files fetched by the previous build workflow.
        return cached(cache / category, name, sha, source=seed if seed.is_file() else None,
                      url=None if offline else url, algorithm=algorithm)

    with ThreadPoolExecutor(max_workers=8) as pool:
        artifacts = list(pool.map(fetch, dict.fromkeys(entries)))
        checkouts = list(pool.map(lambda pair: plugin_checkout(cache, *pair, offline), plugins.items()))
    conda = [artifact for entry, artifact in zip(dict.fromkeys(entries), artifacts) if entry[0] == "conda"]
    npm = [artifact for entry, artifact in zip(dict.fromkeys(entries), artifacts) if entry[0] == "npm"]
    return conda, npm, dict(zip(plugins, checkouts))


def overlay(archive, directory):
    with tarfile.open(archive) as source:
        source.extractall(directory, filter="data")


def create_archive(directory, output):
    with tarfile.open(output, "w:gz", compresslevel=3) as tar:
        tar.add(directory, arcname=directory.name)


def assemble(args, work, release, cached, digest):
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        raise ValueError("component assembly requires Linux x86_64; use fetch to prepare the cache elsewhere")
    packages, npm_packages, plugins = collect(args, cached, digest)
    cache = args.cache
    public = cache / "public"
    custom = VENDOR
    payload = release / "payload"
    payload.mkdir(parents=True)
    for pattern in ("*project-acceptance*", "*dev-rime*"):
        item, = custom.glob(pattern)
        shutil.copy2(item, payload / item.name)
    shutil.copy2(public / "nvim-linux-x86_64-0.12.7.tar.gz",
                 payload / "centos7-dev-neovim-v0.12.7-x86_64.tar.gz")

    overlay(custom / "lazyvim-profile-custom.tar.gz", work)
    profile = work / "centos7-lazyvim"
    overlay(public / "ty-x86_64-linux-musl-1.1.0.tar.gz", work)
    shutil.copy2(work / "ty-x86_64-unknown-linux-musl/ty", profile / "bin/ty")
    lazy = profile / "lazy"
    lazy.mkdir()
    for name, record in lock_json("plugins.json").items():
        target = lazy / name
        target.mkdir()
        with subprocess.Popen(["git", "-C", str(plugins[name]), "archive", record["commit"]],
                              stdout=subprocess.PIPE) as process:
            with tarfile.open(fileobj=process.stdout, mode="r|") as plugin:
                plugin.extractall(target, filter="data")
            if process.wait():
                raise ValueError(f"could not materialize {name}")
    create_archive(profile, payload / "centos7-dev-lazyvim-profile-acceptance-r3.tar.gz")

    overlay(public / "micromamba-2.6.2-1.tar.bz2", work)
    tools = work / "centos7-editor-tools"
    env = dict(os.environ, MAMBA_ROOT_PREFIX=str(work / "mamba"))
    explicit = work / "explicit.txt"
    explicit.write_text("@EXPLICIT\n" + "".join(f"{item.as_uri()}\n" for item in packages))
    subprocess.run([str(work / "bin/micromamba"), "--no-rc", "create", "--offline",
                    "-y", "--prefix", str(tools), "--file", str(explicit)],
                   env=env, check=True)
    overlay(custom / "editor-tools-custom.tar.gz", work)
    npm_dir = tools / "editor-js"
    npm_dir.mkdir()
    for name in ("package.json", "package-lock.json"):
        shutil.copy2(LOCKS / name, npm_dir / name)
    npm_cache = work / "npm-cache"
    node = tools / "bin/node"
    # npm's tarball cache is keyed by the integrity digests recorded in its lockfile.
    npm_cacache = tools / "lib/node_modules/npm/node_modules/cacache"
    subprocess.run([str(node), "-e", """
const fs = require('node:fs')
const cacache = require(process.argv[1])
async function seed() {
  for (const file of process.argv.slice(3))
    await cacache.put(process.argv[2], file, fs.readFileSync(file), { algorithms: ['sha512'] })
}
seed().catch(error => { console.error(error); process.exitCode = 1 })
""", str(npm_cacache), str(npm_cache / "_cacache"), *map(str, npm_packages)], check=True)
    subprocess.run([str(node), str(tools / "lib/node_modules/npm/bin/npm-cli.js"),
                    "ci", "--offline", "--no-audit", "--no-fund", "--ignore-scripts", "--no-update-notifier",
                    "--cache", str(npm_cache)], cwd=npm_dir, check=True)
    subprocess.run([str(tools / "bin/conda-pack"), "--prefix", str(tools),
                    "--arcroot", tools.name, "--n-threads", "2", "--compress-level", "3", "--quiet",
                    "--output", str(payload / "centos7-dev-editor-tools-x86_64-no-nim-sv-ad3921ba.tar.gz")],
                   check=True)

    project, = payload.glob("*project-acceptance*")
    project_dir = work / "project"
    project_dir.mkdir()
    overlay(project, project_dir)
    for module, pattern in (("neovim", "*dev-neovim*"), ("editor-tools", "*editor-tools*"),
                            ("rime", "*dev-rime*")):
        asset, = payload.glob(pattern)
        (project_dir / "centos7-dev/modules" / module / "bundle.sha256").write_text(digest(asset) + "\n")
    create_archive(project_dir / "centos7-dev", project)
