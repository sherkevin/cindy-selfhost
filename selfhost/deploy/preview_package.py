#!/usr/bin/env python3
"""Reproducible offline package, in-place upgrade and rollback for the preview.

The package contains only the self-hosted runtime source, the existing fallback
Web UI and the licenses/source metadata needed to run the preview offline.  It
does not contain profiles, accounts, SQLite databases, node_modules, virtual
environments, the prebuilt original renderer or any Claude binary.

Layout::

    <root>/releases/<version>/       immutable unpacked source tree
    <root>/current -> releases/<v>   active version
    <root>/state.json                current/previous/history
    <root>/backups/                  automatic pre-upgrade profile backups
    <profile>/                       operator data, completely outside <root>

Commands::

    build    build a deterministic package from this checkout
    verify   verify an archive without installing it
    adopt-profile copy/retarget a legacy profile to a new private directory
    install  install/switch to a package version
    upgrade  validate, back up, switch and optionally start a newer version
    rollback switch back to the previous version
    status   show current/previous versions and installed releases

Only Python's standard library is used by the package manager.  The running
preview itself still needs Python 3.11+, aiohttp and PyJWT, and Node 18+ for
the fallback browser UI; see selfhost/docs/PREVIEW-PACKAGE.zh-CN.md.
"""
import argparse
import contextlib
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import time
import uuid

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None
try:
    import msvcrt
except ImportError:  # pragma: no cover - POSIX
    msvcrt = None

ROOT = Path(__file__).resolve().parents[2]
PACKAGE_NAME = "aindy-browser-preview"
FORMAT_VERSION = 1
PROFILE_SCHEMA = 1
STATE_FILE = "state.json"
CURRENT = "current"
RELEASES = "releases"
BACKUPS = "backups"
LOCK_FILE = ".package.lock"
MANIFEST = "manifest.json"
SUMS = "SHA256SUMS"
MAX_ARCHIVE_BYTES = 32 * 1024 * 1024
REQUIRED_FILES = (
    "LICENSE", "NOTICE",
    "selfhost/deploy/preview-release.py",
    "selfhost/deploy/preview-ui.html",
    "selfhost/deploy/preview-ui-server.mjs",
    "selfhost/chat/server.py",
    "selfhost/chat/worktree.py",
    "selfhost/models/__init__.py",
    "selfhost/models/launch_state.py",
    "selfhost/models/local_models.py",
    "selfhost/models/model_cli.py",
    "selfhost/models/model_config.py",
    "selfhost/models/model_groups.py",
    "selfhost/models/model_groups_cli.py",
    "selfhost/models/model_metadata.py",
    "selfhost/models/native_claude.py",
    "selfhost/models/service.py",
    "selfhost/models/usage_ledger.py",
    "selfhost/models/usage_ledger_cli.py",
    "selfhost/models/verify_model.py",
    "selfhost/device/build.mjs",
    "selfhost/device/file-cli.mjs",
    "selfhost/device/file-service.mjs",
    "selfhost/device/file-service-rpc.mjs",
    "selfhost/device/file-transfer.mjs",
    "selfhost/device/gateway.mjs",
    "selfhost/device/preview.mjs",
    "selfhost/device/worker.mjs",
    "apps/host/src/selfhost-web-groups.mjs",
    "apps/host/src/selfhost-web-inbox.mjs",
)
# The v2 runtime contract is used by new builds. Older verified releases
# keep their original required-file set for installation and rollback.
CONVERGENCE_REQUIRED_FILES = (
    "selfhost/deploy/preview_original_web.py",
    "selfhost/models/provider_sharing.py",
    "selfhost/models/provider_sharing_cli.py",
    "selfhost/models/provider_sharing_runner.py",
    "packages/model-providers/catalog/providers.json",
    "apps/host/src/selfhost-web.mjs",
    "apps/host/src/selfhost-web-catalog.mjs",
    "apps/host/src/selfhost-web-partner-status.mjs",
    "apps/host/src/selfhost-web-history.mjs",
    "apps/host/src/selfhost-web-import.mjs",
    "apps/web/shim.js",
)
V2_REQUIRED_FILES = REQUIRED_FILES + CONVERGENCE_REQUIRED_FILES
DRAIN_REQUIRED_FILES = ("selfhost/models/provider_sharing_chat.py",)
V3_REQUIRED_FILES = V2_REQUIRED_FILES + DRAIN_REQUIRED_FILES
CLOSE_REQUIRED_FILES = ("apps/host/src/selfhost-web-worktree.mjs", "selfhost/models/provider_sharing_remote.py")
V4_REQUIRED_FILES = V3_REQUIRED_FILES + CLOSE_REQUIRED_FILES
MODEL_UI_REQUIRED_FILES = (
    "selfhost/deploy/model-health.html",
    "selfhost/deploy/model-health-page.mjs",
    "selfhost/deploy/provider-settings.html",
    "selfhost/deploy/provider-settings-page.mjs",
    "selfhost/models/auxiliary_models.py",
    "selfhost/runner/workspace_tools.py",
)
V5_REQUIRED_FILES = V4_REQUIRED_FILES + MODEL_UI_REQUIRED_FILES + (
    "apps/host/src/selfhost-web-projects.mjs",
    "apps/host/src/selfhost-web-tags.mjs",
    "apps/host/src/profile-settings.mjs",
    "apps/web/selfhost-connection.js",
    "apps/web/analytics-region-guard.js",
)
V6_ADDITIONS = (
    "apps/host/src/server.mjs",
    "selfhost/device/file-web.mjs",
    "selfhost/device/file-browser.html",
    "selfhost/device/file-host.html",
    "apps/web/selfhost-runtime-control.js",
    "selfhost/deploy/usage-price.html",
    "selfhost/deploy/usage-price-page.mjs",
)
V6_REQUIRED_FILES = V5_REQUIRED_FILES + V6_ADDITIONS
V7_ADDITIONS = (
    "selfhost/deploy/original-web.py",
    "selfhost/deploy/local-provider.mjs",
    "apps/host/src/main.ts",
    "apps/host/src/service.mjs",
    "apps/host/src/agent/claude-auth.mjs",
    "apps/host/src/agent/provider-config.ts",
    "apps/host/src/auth-state.ts",
    "apps/host/src/credentials/store.mjs",
)
BILLING_UI_REQUIRED_FILES = (
    "selfhost/deploy/billing.html",
    "selfhost/deploy/billing-page.mjs",
    "selfhost/models/billing_ledger.py",
    "selfhost/models/billing_ledger_cli.py",
)
CURRENT_REQUIRED_FILES = V6_REQUIRED_FILES + V7_ADDITIONS + BILLING_UI_REQUIRED_FILES
LEGACY_REQUIRED_FILES = (
    "LICENSE", "NOTICE",
    "selfhost/deploy/preview-release.py",
    "selfhost/deploy/preview-ui.html",
    "selfhost/deploy/preview-ui-server.mjs",
    "selfhost/chat/server.py",
    "apps/host/src/selfhost-web-groups.mjs",
)


def _required_files(manifest):
    if manifest.get("legacy"):
        return LEGACY_REQUIRED_FILES
    contract = (manifest.get("runtime") or {}).get("requiredFilesVersion")
    version = str(manifest.get("version", ""))
    preview = re.match(r"^0\.1\.0-preview\.(\d+)(?:$|[.+-])", version)
    if contract not in (None, 1, 2, 3, 4, 5, 6, 7):
        raise PackageError("未知的运行文件清单版本")
    if contract == 7 or (contract is None and preview and int(preview.group(1)) >= 9):
        return CURRENT_REQUIRED_FILES
    if contract == 6 or (contract is None and preview and int(preview.group(1)) >= 8):
        return V6_REQUIRED_FILES
    if contract == 5 or (contract is None and preview and int(preview.group(1)) >= 7):
        return V5_REQUIRED_FILES
    if contract == 4 or (contract is None and preview and int(preview.group(1)) >= 6):
        return V4_REQUIRED_FILES
    if contract == 3 or (contract is None and preview and int(preview.group(1)) >= 5):
        return V3_REQUIRED_FILES
    if contract == 2 or (contract is None and preview and int(preview.group(1)) >= 4):
        return V2_REQUIRED_FILES
    return REQUIRED_FILES


class PackageError(Exception):
    """A recoverable operator-facing package error."""


def _json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True)
            + "\n").encode("utf-8")


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path):
    hasher = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError:
        return default


def _write_json(path, value):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(_json_bytes(value))
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _lock_supported():
    return fcntl is not None or msvcrt is not None


def _acquire(descriptor):
    if fcntl is not None:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    else:  # pragma: no cover - Windows
        os.lseek(descriptor, 0, os.SEEK_SET)
        msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)


def _release(descriptor):
    if fcntl is not None:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
    else:  # pragma: no cover - Windows
        os.lseek(descriptor, 0, os.SEEK_SET)
        msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)


@contextlib.contextmanager
def package_lock(root, timeout=120.0):
    if not _lock_supported():
        raise PackageError("当前平台没有受支持的文件锁；拒绝并发修改安装目录")
    root = Path(root)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = root / LOCK_FILE
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                _acquire(descriptor)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise PackageError("另一个安装/升级/回退操作正在进行；请稍后重试")
                time.sleep(0.05)
        yield
    finally:
        try:
            _release(descriptor)
        finally:
            os.close(descriptor)


def _source_bytes(source, relative):
    """Read an allowlisted source file from disk or, for a sparse checkout, Git."""
    path = Path(source) / relative
    if path.is_file() and not path.is_symlink():
        return path.read_bytes()
    try:
        process = subprocess.run(
            ["git", "-C", str(source), "cat-file", "blob", f"HEAD:{relative}"],
            capture_output=True, timeout=20)
    except (OSError, subprocess.SubprocessError) as error:
        raise PackageError(f"源树缺少发布必需文件：{relative}") from error
    if process.returncode != 0:
        raise PackageError(f"源树和 Git 对象都缺少发布必需文件：{relative}")
    return process.stdout


def _source_mode(source, relative):
    path = Path(source) / relative
    if path.is_file() and not path.is_symlink():
        return 0o755 if path.stat().st_mode & 0o111 else 0o644
    return 0o644


def _source_exists(source, relative):
    path = Path(source) / relative
    if path.is_file() and not path.is_symlink():
        return True
    try:
        process = subprocess.run(
            ["git", "-C", str(source), "cat-file", "-e", f"HEAD:{relative}"],
            capture_output=True, timeout=20)
        return process.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _allowed_source(relative):
    relative = Path(relative)
    parts = relative.parts
    normalized = relative.as_posix()
    if not parts or any(part in {".git", "__pycache__", "node_modules",
                                  ".pytest_cache", ".mypy_cache", ".ruff_cache"}
                        for part in parts):
        return False
    if relative.name in (".DS_Store",) or relative.suffix in (".pyc", ".pyo"):
        return False
    explicit = {
        "LICENSE", "NOTICE", "selfhost/RELEASE-BASE.txt", "selfhost/UPSTREAM.json",
        "selfhost/README.md", "apps/host/src/selfhost-web-groups.mjs",
        "apps/web/shim.js",
        "apps/host/src/selfhost-web-inbox.mjs",
    }
    if normalized in explicit or normalized in CURRENT_REQUIRED_FILES:
        return True
    if parts[:2] in (("selfhost", "chat"), ("selfhost", "runner")):
        if relative.name.startswith("test_") and relative.suffix == ".py":
            return False
        return True
    if parts[:2] == ("selfhost", "deploy"):
        return not (relative.name.startswith(".") or relative.suffix == ".log")
    return (parts[:2] == ("selfhost", "docs")
            or parts[:2] == ("selfhost", "models")
            or parts[:2] == ("selfhost", "device")
            or parts[:3] == ("selfhost", "upstream", "cindy-protocol"))


def _git_tracked(source):
    try:
        process = subprocess.run(
            ["git", "-C", str(source), "ls-files", "-z"],
            capture_output=True, timeout=30, check=True)
        return {item.decode("utf-8", "replace")
                for item in process.stdout.split(b"\0") if item}
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        return None


def _source_files(source):
    """Return the runtime allowlist; never include profiles, caches or secrets."""
    source = Path(source).resolve()
    tracked = _git_tracked(source)
    if tracked is not None:
        return sorted(path for path in tracked
                      if _allowed_source(Path(path))
                      and ((source / path).is_file() or path in CURRENT_REQUIRED_FILES))
    paths = [Path("LICENSE"), Path("NOTICE"), Path("selfhost/RELEASE-BASE.txt"),
             Path("selfhost/UPSTREAM.json"), Path("selfhost/README.md"),
             Path("apps/host/src/selfhost-web-groups.mjs"),
             Path("apps/host/src/selfhost-web-inbox.mjs"),
             Path("apps/web/shim.js")]
    paths.extend(Path(path) for path in CURRENT_REQUIRED_FILES)
    for relative in ("selfhost/chat", "selfhost/runner", "selfhost/deploy",
                     "selfhost/docs", "selfhost/models", "selfhost/device",
                     "selfhost/upstream/cindy-protocol"):
        base = source / relative
        if base.is_dir():
            paths.extend(base.rglob("*"))
    result = []
    for path in paths:
        if not path.is_absolute():
            path = source / path
        relative = path.relative_to(source)
        if not path.is_file():
            if relative.as_posix() in CURRENT_REQUIRED_FILES and _source_exists(source, relative.as_posix()):
                result.append(relative.as_posix())
            continue
        if not _allowed_source(relative):
            continue
        result.append(relative.as_posix())
    return sorted(set(result))
def _source_commit(source):
    try:
        commit = subprocess.run(
            ["git", "-C", str(source), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=20, check=True).stdout.strip()
        tree = subprocess.run(
            ["git", "-C", str(source), "rev-parse", "HEAD^{tree}"],
            capture_output=True, text=True, timeout=20, check=True).stdout.strip()
        status = subprocess.run(
            ["git", "-C", str(source), "status", "--porcelain"],
            capture_output=True, text=True, timeout=20, check=True).stdout
        return {"commit": commit, "tree": tree, "dirty": bool(status.strip())}
    except (OSError, subprocess.SubprocessError):
        return {"commit": None, "tree": None, "dirty": None}


def _components(source):
    upstream = _read_json(Path(source) / "selfhost" / "UPSTREAM.json", {}) or {}
    client = upstream.get("client") or {}
    protocol = upstream.get("protocol") or {}
    return [
        {"name": "Cindy", "version": client.get("tag"), "commit": client.get("commit"),
         "license": "Apache-2.0", "included": "LICENSE, NOTICE"},
        {"name": "cindy-protocol", "version": protocol.get("tag") or (protocol.get("commit") or "")[:12],
         "commit": protocol.get("commit"), "license": "Apache-2.0",
         "included": "selfhost/upstream/cindy-protocol"},
        {"name": "aiohttp", "version": "3.14.5", "license": "Apache-2.0",
         "included": False, "requires": "selfhost/chat/requirements.txt"},
        {"name": "PyJWT", "version": "2.15.1", "license": "MIT",
         "included": False, "requires": "selfhost/chat/requirements.txt"},
        {"name": "Node.js", "version": "18+", "license": "MIT",
         "included": False, "requires": "fallback UI / original Web Host"},
        {"name": "remote-file-service", "version": "workspace", "license": "see workspace",
         "included": False, "requires": "device file CLI"},
        {"name": "ws", "version": "lockfile", "license": "MIT",
         "included": False, "requires": "device file CLI"},
        {"name": "Claude Code", "version": "external", "license": "proprietary",
         "included": False, "requires": "operator-installed; never distributed"},
    ]


def _manifest(source, version, files, legacy=False):
    commit = _source_commit(source)
    return {
        "formatVersion": FORMAT_VERSION,
        "package": PACKAGE_NAME,
        "version": version,
        "legacy": bool(legacy),
        "source": {
            "repository": "cindy-selfhost-work",
            "commit": commit.get("commit"),
            "tree": commit.get("tree"),
            "dirty": commit.get("dirty"),
            "releaseBase": (Path(source) / "selfhost" / "RELEASE-BASE.txt").read_text(
                encoding="utf-8").strip() if (Path(source) / "selfhost" / "RELEASE-BASE.txt").is_file() else None,
            "upstream": _read_json(Path(source) / "selfhost" / "UPSTREAM.json", {}),
        },
        "profileSchemaVersion": PROFILE_SCHEMA,
        "reproducible": True,
        "sourceDateEpoch": int(os.environ.get("SOURCE_DATE_EPOCH", "0")),
        "components": _components(source),
        "runtime": {
            "python": "3.11+",
            "pythonPackages": "selfhost/chat/requirements.txt",
            "fallbackUi": True,
            "requiredFilesVersion": 1 if legacy else 7,
            "originalWebBundled": False,
            "originalWebRequires": [
                "prebuilt apps/desktop/.vite/renderer/main_window/index.html",
                "Node 24+ for SQLite task import, and node_modules/tsx",
                "openssl for the loopback HTTPS bridge",
            ],
            "includedRuntime": [] if legacy else [
                "selfhost/chat/worktree.py",
                "selfhost/models/usage_ledger.py",
                "selfhost/models/usage_ledger_cli.py",
                "selfhost/device/file-transfer.mjs",
                "selfhost/device/file-cli.mjs",
                "apps/host/src/selfhost-web-inbox.mjs",
                *CONVERGENCE_REQUIRED_FILES,
                *DRAIN_REQUIRED_FILES,
                *CLOSE_REQUIRED_FILES,
                *V6_ADDITIONS,
                *V7_ADDITIONS,
            ],
            "externalNodePackages": ["ws", "@cindy/remote-file-service",
                                     "@cindy/device-link-relay", "@cindy/agent-net-relay"],
        },
        "files": [{"path": path, "size": len(_source_bytes(source, path)),
                   "sha256": _sha256(_source_bytes(source, path)),
                   "mode": _source_mode(source, path)}
                  for path in files],
        "excluded": ["profiles/user data", "SQLite databases", "node_modules",
                     "virtual environments", "prebuilt original renderer",
                     "Claude Code binaries", "credentials", "logs", "caches"],
    }


def _tar_info(name, mode, size=0, directory=False):
    info = tarfile.TarInfo(name)
    info.size = 0 if directory else size
    info.mode = 0o755 if directory else mode
    info.mtime = 0
    info.uid = 0
    info.gid = 0
    info.uname = ""
    info.gname = ""
    info.type = tarfile.DIRTYPE if directory else tarfile.REGTYPE
    return info


def _build_archive(source, output, version, files, manifest, manifest_bytes, sums_bytes):
    package_dir = f"{PACKAGE_NAME}-{version}"
    output = Path(output)
    output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = output.with_name(output.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("wb") as raw:
            with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as compressed:
                with tarfile.open(fileobj=compressed, mode="w",
                                  format=tarfile.PAX_FORMAT) as archive:
                    archive.addfile(_tar_info(package_dir, 0o755, directory=True))
                    archive.addfile(_tar_info(f"{package_dir}/{MANIFEST}", 0o644,
                                              len(manifest_bytes)),
                                    io.BytesIO(manifest_bytes))
                    archive.addfile(_tar_info(f"{package_dir}/{SUMS}", 0o644,
                                              len(sums_bytes)),
                                    io.BytesIO(sums_bytes))
                    for relative in files:
                        data = _source_bytes(source, relative)
                        archive.addfile(
                            _tar_info(f"{package_dir}/{relative}",
                                      _source_mode(source, relative), len(data)),
                            io.BytesIO(data))
        os.chmod(temporary, 0o600)
        os.replace(temporary, output)
    finally:
        temporary.unlink(missing_ok=True)
    archive_sha = _sha256_file(output)
    sidecar = output.with_name(output.name + ".sha256")
    sidecar.write_text(f"{archive_sha}  {output.name}\n", encoding="utf-8")
    os.chmod(sidecar, 0o600)
    return {"ok": True, "archive": str(output), "sha256": archive_sha,
            "sidecar": str(sidecar), "version": version,
            "manifest": manifest, "bytes": output.stat().st_size}


def build(source, output, version, legacy=False):
    if not re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z.+-]{0,63}", version or ""):
        raise PackageError("版本号必须由字母、数字、点、加号或短横组成，且以字母/数字开头")
    source = Path(source).resolve()
    if not (source / "selfhost" / "deploy" / "preview-release.py").is_file():
        raise PackageError(f"源目录不是自托管预览检出：{source}")
    files = _source_files(source)
    if not files:
        raise PackageError("没有找到可打包文件")
    required = LEGACY_REQUIRED_FILES if legacy else CURRENT_REQUIRED_FILES
    missing = [path for path in required if path not in files]
    if missing:
        raise PackageError("源树缺少发布必需文件：" + "、".join(missing))
    manifest = _manifest(source, version, files, legacy=legacy)
    manifest_bytes = _json_bytes(manifest)
    sums = "".join(f"{_sha256(_source_bytes(source, path))}  {path}\n" for path in files)
    sums += f"{_sha256(manifest_bytes)}  {MANIFEST}\n"
    return _build_archive(source, output, version, files, manifest, manifest_bytes,
                          sums.encode("utf-8"))


def _safe_member(name):
    normalized = name.replace("\\", "/")
    if (not normalized
            or normalized.startswith("/")
            or "\x00" in normalized
            or ".." in normalized.split("/")):
        raise PackageError(f"归档包含不安全的路径：{name}")
    return normalized


def _read_archive(archive):
    archive = Path(archive).resolve()
    if not archive.is_file():
        raise PackageError(f"找不到包归档：{archive}")
    if archive.stat().st_size > MAX_ARCHIVE_BYTES:
        raise PackageError("包归档超过大小上限；拒绝读取")
    try:
        with tarfile.open(archive, mode="r:gz") as tar:
            members = tar.getmembers()
            names = [member.name for member in members]
            if len(names) != len(set(names)):
                raise PackageError("包归档包含重复成员")
            if not names:
                raise PackageError("包归档为空")
            roots = {name.split("/", 1)[0] for name in names}
            if len(roots) != 1:
                raise PackageError("包归档必须只有一个顶层目录")
            root = roots.pop()
            if not re.fullmatch(re.escape(PACKAGE_NAME) + r"-[0-9A-Za-z.+-]+", root):
                raise PackageError("包归档顶层目录名无效")
            for member in members:
                _safe_member(member.name)
                if member.issym() or member.islnk() or not (member.isfile() or member.isdir()):
                    raise PackageError(f"包归档包含不支持的成员：{member.name}")
            manifest_name = f"{root}/{MANIFEST}"
            if names.count(manifest_name) != 1:
                raise PackageError("包归档缺少唯一 manifest.json")
            stream = tar.extractfile(manifest_name)
            if stream is None:
                raise PackageError("manifest.json 不可读")
            manifest = json.loads(stream.read().decode("utf-8"))
            if not isinstance(manifest, dict):
                raise PackageError("manifest.json 不是对象")
            if manifest.get("formatVersion") != FORMAT_VERSION:
                raise PackageError("不支持的包格式版本")
            if manifest.get("package") != PACKAGE_NAME:
                raise PackageError("包名不匹配")
            version = manifest.get("version")
            if root != f"{PACKAGE_NAME}-{version}":
                raise PackageError("包版本与顶层目录不一致")
            records = manifest.get("files")
            if not isinstance(records, list) or not records:
                raise PackageError("manifest 缺少文件清单")
            expected = {}
            for record in records:
                path = record.get("path")
                if not isinstance(path, str):
                    raise PackageError("manifest 文件路径无效")
                _safe_member(path)
                if path in expected:
                    raise PackageError(f"manifest 文件重复：{path}")
                expected[path] = record
            actual = {name[len(root) + 1:] for name in names
                      if name != root and name != f"{root}/{MANIFEST}"
                      and name != f"{root}/{SUMS}"}
            if actual != set(expected):
                raise PackageError("manifest 与归档成员不一致")
            missing = [path for path in _required_files(manifest) if path not in expected]
            if missing:
                raise PackageError("归档缺少发布必需文件：" + "、".join(missing))
            sums_name = f"{root}/{SUMS}"
            if names.count(sums_name) != 1:
                raise PackageError("缺少 SHA256SUMS")
            sums_stream = tar.extractfile(sums_name)
            sums_data = sums_stream.read().decode("utf-8") if sums_stream else ""
            sums_map = {}
            for line in sums_data.splitlines():
                parts = line.split("  ", 1)
                if len(parts) != 2 or parts[1] in sums_map:
                    raise PackageError("SHA256SUMS 格式无效或重复")
                sums_map[parts[1]] = parts[0]
            if set(sums_map) != set(expected) | {MANIFEST}:
                raise PackageError("SHA256SUMS 文件清单不一致")
            for path, record in expected.items():
                member = tar.getmember(f"{root}/{path}")
                if not member.isfile():
                    raise PackageError(f"包成员不是普通文件：{path}")
                if member.size != record.get("size"):
                    raise PackageError(f"包成员大小不符：{path}")
                stream = tar.extractfile(member)
                if stream is None:
                    raise PackageError(f"包成员不可读：{path}")
                data = stream.read()
                if _sha256(data) != record.get("sha256"):
                    raise PackageError(f"包成员校验失败：{path}")
                if sums_map[path] != record.get("sha256"):
                    raise PackageError(f"SHA256SUMS 校验失败：{path}")
            if sums_map[MANIFEST] != _sha256(_json_bytes(manifest)):
                raise PackageError("manifest SHA256SUMS 校验失败")
            return manifest, _sha256_file(archive), archive
    except (tarfile.TarError, OSError, EOFError, ValueError, KeyError) as error:
        if isinstance(error, PackageError):
            raise
        raise PackageError(f"损坏或不可读的包归档：{type(error).__name__}") from error


def verify(archive):
    manifest, archive_sha, _ = _read_archive(archive)
    return {"ok": True, "archive": str(Path(archive).resolve()),
            "sha256": archive_sha, "version": manifest["version"],
            "files": len(manifest["files"]), "manifest": manifest}


def _extract(archive, destination, manifest):
    archive = Path(archive).resolve()
    destination = Path(destination)
    root = f"{PACKAGE_NAME}-{manifest['version']}"
    with tarfile.open(archive, mode="r:gz") as tar:
        for record in manifest["files"]:
            relative = _safe_member(record["path"])
            member = tar.getmember(f"{root}/{relative}")
            stream = tar.extractfile(member)
            data = stream.read() if stream else b""
            if len(data) != record.get("size") or _sha256(data) != record.get("sha256"):
                raise PackageError(f"解包校验失败：{relative}")
            target = (destination / relative).resolve()
            if not target.is_relative_to(destination.resolve()):
                raise PackageError(f"包路径越界：{relative}")
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                                 int(record.get("mode", 0o644)))
            try:
                with os.fdopen(descriptor, "wb") as output:
                    output.write(data)
            finally:
                try:
                    os.chmod(target, int(record.get("mode", 0o644)))
                except OSError:
                    pass
    # The manifest and checksum file are part of the installed release.
    with tarfile.open(archive, mode="r:gz") as tar:
        for name in (MANIFEST, SUMS):
            stream = tar.extractfile(f"{root}/{name}")
            if stream is None:
                raise PackageError(f"缺少 {name}")
            target = destination / name
            target.write_bytes(stream.read())
            os.chmod(target, 0o644)


def _release_path(root, version):
    return Path(root) / RELEASES / version


def _switch_current(root, version):
    root = Path(root)
    temporary = root / (CURRENT + "." + uuid.uuid4().hex)
    target = Path(RELEASES) / version
    try:
        os.symlink(str(target), temporary)
        os.replace(temporary, root / CURRENT)
    finally:
        temporary.unlink(missing_ok=True)


def _installed_manifest(root, version):
    path = _release_path(root, version) / MANIFEST
    try:
        manifest = _read_json(path)
    except ValueError as error:
        raise PackageError(f"版本 manifest 损坏：{path}") from error
    if not isinstance(manifest, dict):
        raise PackageError(f"版本目录不完整：{path}")
    return manifest


def _same_manifest(left, right):
    return (left.get("version") == right.get("version")
            and left.get("source", {}).get("commit") == right.get("source", {}).get("commit")
            and left.get("files") == right.get("files"))


def _current_version(root):
    current = Path(root) / CURRENT
    if not current.is_symlink():
        return None
    try:
        return Path(os.readlink(current)).name
    except OSError:
        return None


def _reconcile_state(root):
    """Make state.current follow the actual current symlink after a crash."""
    state = _state(root)
    actual = _current_version(root)
    if actual and state.get("current") != actual:
        _update_state(root, actual, state.get("current"), [], "", actual)
        state = _state(root)
    return state


def _repair_missing(archive, release, manifest, missing):
    release = Path(release)
    expected = {record["path"]: record for record in manifest["files"]}
    root = f"{PACKAGE_NAME}-{manifest['version']}"
    with tarfile.open(Path(archive).resolve(), mode="r:gz") as tar:
        for relative in missing:
            record = expected.get(relative)
            if record is None:
                raise PackageError(f"可信归档缺少已安装版本所需文件：{relative}")
            member = tar.getmember(f"{root}/{relative}")
            stream = tar.extractfile(member)
            data = stream.read() if stream else b""
            if len(data) != record.get("size") or _sha256(data) != record.get("sha256"):
                raise PackageError(f"修复文件校验失败：{relative}")
            target = (release / relative).resolve()
            if not target.is_relative_to(release.resolve()):
                raise PackageError(f"修复路径越界：{relative}")
            if target.exists():
                raise PackageError(f"修复目标已存在，不会覆盖本地文件：{relative}")
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                                 int(record.get("mode", 0o644)))
            try:
                with os.fdopen(descriptor, "wb") as output:
                    output.write(data)
            finally:
                os.chmod(target, int(record.get("mode", 0o644)))


def _verify_release(root, version, manifest, repair_archive=None):
    """Verify actual installed bytes and required entry files.

    Missing files can be repaired from the trusted same-version archive. Modified
    files are never overwritten: local edits are preserved and the operation is
    refused with a recovery instruction.
    """
    release = _release_path(root, version)
    if not release.is_dir():
        raise PackageError(f"版本目录不存在：{release}")
    expected = {record["path"]: record for record in manifest.get("files", [])}
    missing, modified = [], []
    for relative, record in expected.items():
        path = release / relative
        if path.is_symlink() or (path.exists() and not path.is_file()):
            modified.append(relative)
        elif not path.is_file():
            missing.append(relative)
        elif (path.stat().st_size != record.get("size")
              or _sha256_file(path) != record.get("sha256")):
            modified.append(relative)
    for relative in _required_files(manifest):
        if relative not in expected or not (release / relative).is_file():
            missing.append(relative)
    missing = sorted(set(missing))
    modified = sorted(set(modified))
    if modified:
        raise PackageError(
            "已安装版本文件被修改，不会静默覆盖本地编辑："
            + "、".join(modified)
            + "。请用可信归档安装到新版本，或明确恢复该版本。")
    repaired = False
    if missing:
        if repair_archive is None:
            raise PackageError(
                "已安装版本缺少必要文件：" + "、".join(missing)
                + "。请用可信同版本归档执行 install 修复，或从备份恢复。")
        _repair_missing(repair_archive, release, manifest, missing)
        for relative in missing:
            record = expected.get(relative)
            if record is None:
                raise PackageError(f"可信归档缺少已安装版本所需文件：{relative}")
            path = release / relative
            if (not path.is_file() or path.stat().st_size != record.get("size")
                    or _sha256_file(path) != record.get("sha256")):
                raise PackageError(f"修复后校验失败：{relative}")
        repaired = True
    return {"ok": True, "version": version, "repaired": repaired,
            "missing": missing, "modified": modified,
            "requiredFilesPresent": all((release / path).is_file()
                                        for path in _required_files(manifest))}


def _state(root):
    try:
        state = _read_json(Path(root) / STATE_FILE)
    except ValueError as error:
        raise PackageError(f"安装状态损坏：{Path(root) / STATE_FILE}") from error
    return state if isinstance(state, dict) else {}


def _installed_versions(root):
    base = Path(root) / RELEASES
    if not base.is_dir():
        return []
    return sorted(path.name for path in base.iterdir()
                  if path.is_dir() and (path / MANIFEST).is_file())


def _update_state(root, current, previous, history, archive_sha, version):
    state = _state(root)
    entries = state.get("history") if isinstance(state.get("history"), list) else []
    entries.append({"version": version, "archiveSha256": archive_sha,
                    "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z")})
    _write_json(Path(root) / STATE_FILE, {
        "schemaVersion": 1, "current": current, "previous": previous,
        "history": entries[-30:],
    })


def _retarget_profile_config(config, target):
    target = Path(target)
    config["profile"] = str(target)
    config["database"] = str(target / "data" / "preview.sqlite")
    config["log"] = str(target / "logs" / "server.log")
    real = config.get("real")
    if isinstance(real, dict):
        real["managerTokenFile"] = str(target / "runner" / "partners" / "manager.token")
        real["settingsFile"] = str(target / "runner" / "model-settings.json")
        for partner in real.get("partners", []):
            index = partner.get("index")
            partner["runnerConfig"] = str(
                target / "runner" / "partners" / f"partner-{index}" / "runner.json")
            partner["tokenFile"] = str(
                target / "runner" / "partners" / f"partner-{index}.token")
            partner["stateDir"] = str(
                target / "runner" / "partners" / f"partner-{index}" / "state")
            partner["log"] = str(target / "logs" / f"runner-{index}.log")
            partner["receipt"] = str(target / "logs" / f"runner-{index}-receipt.jsonl")
    return config


def adopt_profile(source_profile, data_dir):
    """Copy a stopped profile to a new private directory and retarget paths.

    This is the migration path for deployments that only have a profile (or an
    old release with no package manifest). The source directory is never
    modified; local account tokens and history stay in the copy.
    """
    source = Path(source_profile).resolve()
    target = Path(data_dir).resolve()
    if not (source / "config.json").is_file():
        raise PackageError(f"源 profile 缺少 config.json：{source}")
    if (source / "run.json").exists():
        raise PackageError("源 profile 仍在运行；请先停止再迁移")
    if target.exists() and any(target.iterdir()):
        raise PackageError("迁移目标已存在且非空；请换一个空目录")
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        shutil.copytree(source, target, dirs_exist_ok=True, symlinks=True)
        config_path = target / "config.json"
        config = _read_json(config_path)
        if not isinstance(config, dict):
            raise PackageError("源 profile 的 config.json 无效")
        _write_json(config_path, _retarget_profile_config(config, target))
        ui_path = target / "runner" / "ui-real.json"
        ui = _read_json(ui_path)
        if isinstance(ui, dict):
            real = ui.get("real")
            if isinstance(real, dict):
                real["managerTokenFile"] = str(
                    target / "runner" / "partners" / "manager.token")
                real["settingsFile"] = str(target / "runner" / "model-settings.json")
            _write_json(ui_path, ui)
        for path in (target, target / "data", target / "logs", target / "runner",
                     target / "runner" / "partners"):
            if path.is_dir():
                os.chmod(path, 0o700)
        return {"ok": True, "sourceProfile": str(source), "profile": str(target),
                "database": str(target / "data" / "preview.sqlite"),
                "accountPreserved": (target / "account.json").is_file()}
    except BaseException:
        raise


def install(archive, root, version=None):
    manifest, archive_sha, _ = _read_archive(archive)
    if version is not None and version != manifest["version"]:
        raise PackageError("--version 与归档 manifest 不一致")
    root = Path(root).resolve()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with package_lock(root):
        return _install_locked(archive, root, manifest, archive_sha)


def _install_locked(archive, root, manifest, archive_sha):
        state = _reconcile_state(root)
        old = state.get("current")
        release = _release_path(root, manifest["version"])
        existed = release.exists()
        repaired = False
        if existed:
            installed = _installed_manifest(root, manifest["version"])
            if not _same_manifest(installed, manifest):
                raise PackageError("目标版本目录已存在但内容不同；请换一个版本号或先清理")
            verification = _verify_release(root, manifest["version"], manifest,
                                            repair_archive=archive)
            repaired = verification["repaired"]
        else:
            temporary = Path(root) / RELEASES / (".tmp-" + uuid.uuid4().hex)
            temporary.mkdir(mode=0o700, parents=True, exist_ok=True)
            try:
                _extract(archive, temporary, manifest)
                os.replace(temporary, release)
            finally:
                shutil.rmtree(temporary, ignore_errors=True)
            verification = _verify_release(root, manifest["version"], manifest)
        if old != manifest["version"]:
            _switch_current(root, manifest["version"])
            _update_state(root, manifest["version"], old, [], archive_sha,
                          manifest["version"])
            previous = old
        else:
            previous = state.get("previous")
        return {"ok": True, "root": str(root), "version": manifest["version"],
                "previous": previous, "alreadyInstalled": existed and not repaired,
                "repaired": repaired,
                "archiveSha256": archive_sha,
                "currentPath": str(root / CURRENT),
                "verification": verification,
                "manifest": manifest}


def _preview_script(root, name="preview-release.py"):
    return Path(root) / CURRENT / "selfhost" / "deploy" / name


def _run_preview(root, profile, command, *arguments, expect=(0,)):
    script = _preview_script(root)
    argv = [sys.executable, str(script), command, "--data-dir", str(profile),
            *arguments, "--json"]
    process = subprocess.run(argv, capture_output=True, text=True, timeout=360)
    try:
        body = json.loads(process.stdout)
    except ValueError:
        body = None
    if process.returncode not in expect:
        detail = (process.stderr or process.stdout).strip()
        raise PackageError(f"已安装版本执行 {command} 失败（{process.returncode}）：{detail[-1000:]}")
    return process.returncode, body


def _profile_status(root, profile):
    code, body = _run_preview(root, profile, "status", expect=(0, 3))
    return code, body or {}


def _active_tasks(profile):
    database = Path(profile) / "data" / "preview.sqlite"
    if not database.is_file():
        return 0
    connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    try:
        row = connection.execute(
            "SELECT count(*) FROM group_work WHERE status IN "
            "('queued','running','stopping','needs_input')").fetchone()
        return int(row[0] if row else 0)
    except sqlite3.Error:
        return 0
    finally:
        connection.close()


def _profile_schema(profile):
    config = _read_json(Path(profile) / "config.json", {}) or {}
    value = config.get("schemaVersion")
    return value if isinstance(value, int) else 0


def _backup_profile(root, profile, version, target_version):
    directory = Path(root) / BACKUPS
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    output = directory / f"{version}-before-{target_version}-{time.strftime('%Y%m%d%H%M%S')}.tar.gz"
    try:
        _run_preview(root, profile, "backup", "--output", str(output))
        return str(output)
    except PackageError as error:
        # preview.1 predates the backup command. Keep the same recoverable
        # boundary by making a private raw profile copy rather than switching
        # code without any rollback artifact.
        if "invalid choice: 'backup'" not in str(error):
            raise
        copy = output.with_name(output.name + ".profile")
        shutil.copytree(profile, copy, symlinks=True)
        return str(copy)


def _preflight(root, profile, manifest, allow_active=False):
    if not (Path(profile) / "config.json").is_file():
        raise PackageError(f"profile 尚未初始化：{profile}")
    code, status = _profile_status(root, profile)
    if code == 0 or status.get("process") or status.get("running"):
        raise PackageError("预览仍在运行；请先执行已安装版本的 stop，再升级/回退")
    if status.get("runRecordUnverified"):
        raise PackageError("运行记录里的进程无法验证；请先人工确认并清理 run.json")
    if _profile_schema(profile) > int(manifest.get("profileSchemaVersion", PROFILE_SCHEMA)):
        backup = _backup_profile(root, profile, _state(root).get("current") or "unknown",
                                 manifest["version"])
        raise PackageError(
            f"profile 数据格式比目标包新，不能强制降级；已生成可恢复备份：{backup}。"
            "请明确恢复/迁移后再启动")
    active = _active_tasks(profile)
    if active and not allow_active:
        backup = _backup_profile(root, profile, _state(root).get("current") or "unknown",
                                 manifest["version"])
        raise PackageError(
            f"预览有 {active} 个在途任务；未切换版本。已生成可恢复备份：{backup}。"
            "确认可取消/完成这些任务后重试（或显式使用 --allow-active）")
    return status


def upgrade(archive, root, profile=None, allow_active=False, backup=True, start=False):
    manifest, archive_sha, _ = _read_archive(archive)
    root = Path(root).resolve()
    with package_lock(root):
        state = _reconcile_state(root)
        current = state.get("current")
        if not current:
            raise PackageError("安装目录还没有 current 版本；先执行 install")
        if current == manifest["version"]:
            installed = _installed_manifest(root, current)
            if not _same_manifest(installed, manifest):
                raise PackageError("同版本归档内容与已安装内容不同；拒绝伪同版本升级")
            result = _install_locked(archive, root, manifest, archive_sha)
            result["previous"] = state.get("previous")
            return result
        # The source/current version must itself be intact before we touch a
        # pointer; otherwise rollback would have no working version to keep.
        _verify_release(root, current, _installed_manifest(root, current))
        backup_path = None
        if profile:
            profile = Path(profile).resolve()
            _preflight(root, profile, manifest, allow_active=allow_active)
            if backup:
                backup_path = _backup_profile(root, profile, current, manifest["version"])
        result = _install_locked(archive, root, manifest, archive_sha)
        if start and profile:
            code, body = _run_preview(root, profile, "start", expect=(0, 2))
            if code != 0:
                # Keep the old code and data; let the operator retry or roll back.
                _switch_current(root, current)
                _update_state(root, current, manifest["version"], [], "", current)
                raise PackageError(
                    f"新版本 {manifest['version']} 启动失败；已恢复 {current}。"
                    f"可恢复备份：{backup_path or '未创建'}")
            result["started"] = body
        result["backup"] = backup_path
        return result


def rollback(root, profile=None, to=None, start=False):
    root = Path(root).resolve()
    with package_lock(root):
        state = _reconcile_state(root)
        current = state.get("current")
        target = to or state.get("previous")
        if not current:
            raise PackageError("安装目录没有 current 版本")
        if not target:
            raise PackageError("没有可回退的前一版本；请用 --to 指定已安装版本")
        if target == current:
            raise PackageError("目标版本与当前版本相同")
        release = _release_path(root, target)
        if not release.is_dir() or not (release / MANIFEST).is_file():
            raise PackageError(f"目标版本不完整：{target}")
        manifest = _installed_manifest(root, target)
        _verify_release(root, target, manifest)
        if profile:
            profile = Path(profile).resolve()
            _preflight(root, profile, manifest)
        _switch_current(root, target)
        _update_state(root, target, current, [], _sha256_file(release / MANIFEST), target)
        result = {"ok": True, "root": str(root), "version": target,
                  "previous": current, "currentPath": str(root / CURRENT)}
        if start and profile:
            code, body = _run_preview(root, profile, "start", expect=(0, 2))
            if code != 0:
                _switch_current(root, current)
                _update_state(root, current, target, [], _sha256_file(release / MANIFEST), current)
                raise PackageError(f"回退版本 {target} 启动失败；已恢复 {current} 和原数据")
            result["started"] = body
        return result


def status(root, profile=None):
    root = Path(root).resolve()
    with package_lock(root):
        state = _reconcile_state(root)
        current = state.get("current")
        if not current:
            raise PackageError("安装目录还没有安装版本")
        manifest = _installed_manifest(root, current)
        result = {"ok": True, "root": str(root), "current": current,
                  "previous": state.get("previous"), "currentPath": str(root / CURRENT),
                  "versions": _installed_versions(root),
                  "sourceCommit": manifest.get("source", {}).get("commit"),
                  "profileSchemaVersion": manifest.get("profileSchemaVersion")}
        try:
            verification = _verify_release(root, current, manifest)
            result["installedFilesValid"] = True
            result["repaired"] = verification["repaired"]
        except PackageError as error:
            result["ok"] = False
            result["installedFilesValid"] = False
            result["error"] = str(error)
        if profile:
            code, body = _profile_status(root, Path(profile).resolve())
            result["profile"] = {"path": str(Path(profile).resolve()),
                                 "running": bool(code == 0 or body.get("process")),
                                 "status": body}
        return result


def _common_output(value, json_mode, human):
    if json_mode:
        print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        for line in human:
            print(line)
    return 0


def command_build(args):
    result = build(args.source, args.output, args.version, legacy=args.legacy)
    return _common_output(result, args.json, [
        f"已生成离线包：{result['archive']}",
        f"版本：{result['version']}；大小：{result['bytes']} 字节",
        f"SHA-256：{result['sha256']}",
        f"文件数：{len(result['manifest']['files'])}",
    ])


def command_verify(args):
    result = verify(args.archive)
    return _common_output(result, args.json, [
        f"包归档有效：{result['archive']}",
        f"版本：{result['version']}；文件：{result['files']}",
        f"SHA-256：{result['sha256']}",
    ])


def command_adopt_profile(args):
    result = adopt_profile(args.source_profile, args.data_dir)
    return _common_output(result, args.json, [
        f"已迁移 profile：{result['profile']}",
        "源 profile 未修改；账号令牌和历史数据保留在目标目录。",
    ])


def command_install(args):
    result = install(args.archive, args.root, args.version)
    return _common_output(result, args.json, [
        f"已安装版本：{result['version']}（当前：{result['currentPath']}）",
        f"前一版本：{result['previous'] or '无'}",
    ])


def command_upgrade(args):
    result = upgrade(args.archive, args.root, profile=args.profile,
                     allow_active=args.allow_active, backup=not args.no_backup,
                     start=args.start)
    return _common_output(result, args.json, [
        f"升级完成：{result['version']}（前一版本：{result['previous'] or '无'}）",
        f"自动备份：{result.get('backup') or '未创建'}",
    ])


def command_rollback(args):
    result = rollback(args.root, profile=args.profile, to=args.to, start=args.start)
    return _common_output(result, args.json, [
        f"已回退：{result['version']}（前一版本：{result['previous']}）",
        f"当前：{result['currentPath']}",
    ])


def command_status(args):
    result = status(args.root, profile=args.profile)
    code = _common_output(result, args.json, [
        f"当前版本：{result['current']}",
        f"前一版本：{result['previous'] or '无'}",
        f"安装目录：{result['root']}",
        f"已安装：{', '.join(result['versions'])}",
        f"已安装文件完整：{'是' if result.get('installedFilesValid') else '否'}",
    ])
    return 2 if not result.get("ok") else code


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    build_parser = sub.add_parser("build", help="build a deterministic offline package")
    build_parser.add_argument("--source", default=str(ROOT))
    build_parser.add_argument("--version", required=True)
    build_parser.add_argument("--legacy", action="store_true",
                              help="build a preview.1-compatible legacy transition package")
    build_parser.add_argument("--output", required=True)
    build_parser.add_argument("--json", action="store_true")
    build_parser.set_defaults(handler=command_build)

    verify_parser = sub.add_parser("verify", help="verify an archive")
    verify_parser.add_argument("--archive", required=True)
    verify_parser.add_argument("--json", action="store_true")
    verify_parser.set_defaults(handler=command_verify)

    adopt_parser = sub.add_parser("adopt-profile", help="copy/retarget a legacy profile")
    adopt_parser.add_argument("--source-profile", required=True)
    adopt_parser.add_argument("--data-dir", required=True)
    adopt_parser.add_argument("--json", action="store_true")
    adopt_parser.set_defaults(handler=command_adopt_profile)

    install_parser = sub.add_parser("install", help="install/switch a version")
    install_parser.add_argument("--archive", required=True)
    install_parser.add_argument("--root", required=True)
    install_parser.add_argument("--version")
    install_parser.add_argument("--json", action="store_true")
    install_parser.set_defaults(handler=command_install)

    upgrade_parser = sub.add_parser("upgrade", help="upgrade a stopped profile")
    upgrade_parser.add_argument("--archive", required=True)
    upgrade_parser.add_argument("--root", required=True)
    upgrade_parser.add_argument("--profile")
    upgrade_parser.add_argument("--no-backup", action="store_true")
    upgrade_parser.add_argument("--allow-active", action="store_true")
    upgrade_parser.add_argument("--start", action="store_true")
    upgrade_parser.add_argument("--json", action="store_true")
    upgrade_parser.set_defaults(handler=command_upgrade)

    rollback_parser = sub.add_parser("rollback", help="roll back to a previous version")
    rollback_parser.add_argument("--root", required=True)
    rollback_parser.add_argument("--profile")
    rollback_parser.add_argument("--to")
    rollback_parser.add_argument("--start", action="store_true")
    rollback_parser.add_argument("--json", action="store_true")
    rollback_parser.set_defaults(handler=command_rollback)

    status_parser = sub.add_parser("status", help="show installed versions")
    status_parser.add_argument("--root", required=True)
    status_parser.add_argument("--profile")
    status_parser.add_argument("--json", action="store_true")
    status_parser.set_defaults(handler=command_status)

    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except PackageError as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False,
                         indent=2, sort_keys=True))
        return 2


if __name__ == "__main__":
    sys.exit(main())
