#!/usr/bin/env python3
"""Assemble and start the existing v0.1.150 original Web renderer for a preview.

This does not rebuild the renderer and does not copy node_modules. It verifies
the already-built renderer/Host assets, records their source commit, licenses
and SHA-256 digests, and creates an isolated assembly directory of symlinks for
the installed preview package. Missing or changed assets fail with an explicit
diagnostic; the frozen preview archive is never modified.

Commands::

    check    verify existing assets without creating an assembly
    assemble create <root>/original-web-repo from verified assets
    verify   recheck an installed assembly and its recorded digests
    start    start the package's original-web.py against the assembly
    status   query the original Web launcher
    stop     stop the original Web launcher
"""
import argparse
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
ASSEMBLY = "original-web-repo"
MANIFEST = "original-web-assembly.json"
ASSET_MANIFEST = "original-web-assets.json"
ASSET_FORMAT = 1
ASSET_PACKAGE = "aindy-original-web-assets"
ADAPTER_FILES = (
    "apps/host/src/selfhost-web.mjs",
    "apps/host/src/selfhost-web-groups.mjs",
    "apps/host/src/selfhost-web-inbox.mjs",
    "apps/host/src/selfhost-web-catalog.mjs",
    "apps/host/src/selfhost-web-partner-status.mjs",
    "apps/host/src/selfhost-web-history.mjs",
    "apps/host/src/selfhost-web-import.mjs",
    "apps/web/shim.js",
)
V3_ADAPTER_FILES = ADAPTER_FILES
V4_ADAPTER_FILES = V3_ADAPTER_FILES + ("apps/host/src/selfhost-web-worktree.mjs",)
V5_ADAPTER_FILES = V4_ADAPTER_FILES + (
    "apps/host/src/selfhost-web-projects.mjs",
    "apps/host/src/selfhost-web-tags.mjs",
    "apps/host/src/profile-settings.mjs",
    "apps/web/selfhost-connection.js",
    "apps/web/analytics-region-guard.js",
)
V6_ADAPTER_FILES = V5_ADAPTER_FILES + ("apps/web/selfhost-runtime-control.js", "apps/host/src/server.mjs")
ADAPTER_FILES = V6_ADAPTER_FILES + (
    "apps/host/src/main.ts",
    "apps/host/src/service.mjs",
    "apps/host/src/agent/claude-auth.mjs",
    "apps/host/src/agent/provider-config.ts",
    "apps/host/src/auth-state.ts",
    "apps/host/src/credentials/store.mjs",
)
REQUIRED = (
    "apps/desktop/.vite/renderer/main_window/index.html",
    "apps/desktop/.vite/renderer/main_window/assets",
    "apps/host/src/main.ts",
    "apps/host/src/loaders/register-raw.mjs",
    "apps/host/package.json",
    "apps/desktop/package.json",
    "node_modules/tsx/package.json",
    "package.json",
    "LICENSE",
    "NOTICE",
) + V4_ADAPTER_FILES  # Preserve the inventory of existing external assemblies.


class AssemblyError(Exception):
    pass


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


def _file_sha(path):
    hasher = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _tree_sha(path):
    path = Path(path)
    if not path.is_dir():
        return None
    hasher = hashlib.sha256()
    for item in sorted(path.rglob("*")):
        if item.is_file() and not item.is_symlink():
            relative = item.relative_to(path).as_posix()
            hasher.update(relative.encode("utf-8"))
            hasher.update(b"\0")
            hasher.update(bytes.fromhex(_file_sha(item)))
    return hasher.hexdigest()


def _git_commit(path):
    try:
        return subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"],
                              capture_output=True, text=True, timeout=20,
                              check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def _asset_source_commit(assets):
    git_commit = _git_commit(assets)
    if git_commit:
        return git_commit
    manifest = _read_json_bundle(Path(assets) / "manifest.json")
    if isinstance(manifest, dict) and manifest.get("kind") == "original-web-assets":
        return manifest.get("sourceCommit")
    return None


def _read_json_bundle(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _asset_report(assets, node_modules=None):
    assets = Path(assets).resolve()
    node_modules = Path(node_modules).resolve() if node_modules else assets / "node_modules"
    missing = []
    files = {}
    for relative in REQUIRED:
        if relative.startswith("node_modules/"):
            path = node_modules / relative[len("node_modules/"):]
        else:
            path = assets / relative
        if relative.endswith("/assets"):
            if not path.is_dir():
                missing.append(relative)
                continue
            files[relative] = {"kind": "directory", "sha256": _tree_sha(path)}
        elif not path.is_file():
            missing.append(relative)
        else:
            files[relative] = {"kind": "file", "size": path.stat().st_size,
                               "sha256": _file_sha(path)}
    return {"assets": str(assets), "commit": _asset_source_commit(assets),
            "nodeModules": str(node_modules), "missing": missing, "files": files,
            "licenses": {"LICENSE": str(assets / "LICENSE"),
                         "NOTICE": str(assets / "NOTICE")}}


def _asset_links(assets, node_modules=None, harness=None):
    assets = Path(assets)
    node_modules = Path(node_modules) if node_modules else assets / "node_modules"
    if harness is None:
        return {"apps": assets / "apps", "node_modules": node_modules,
                "package.json": assets / "package.json",
                "LICENSE": assets / "LICENSE", "NOTICE": assets / "NOTICE"}
    harness = Path(harness).resolve()
    return {"apps/host": assets / "apps" / "host",
            "apps/desktop": assets / "apps" / "desktop",
            "apps/web": assets / "apps" / "web",
            "apps/claude-code-bin": harness.parent.parent,
            "node_modules": node_modules, "package.json": assets / "package.json",
            "LICENSE": assets / "LICENSE", "NOTICE": assets / "NOTICE"}


def _adapters(version):
    if version in (2, 3):
        return V3_ADAPTER_FILES
    if version == 4:
        return V4_ADAPTER_FILES
    if version == 5:
        return V5_ADAPTER_FILES
    if version == 6:
        return V6_ADAPTER_FILES
    if version == 7:
        return ADAPTER_FILES
    raise AssemblyError("未知的运行文件清单版本")


def _check_v6_renderer(assets):
    # Only follow Vite entry imports. An unused new chunk beside an old build is insufficient.
    renderer = Path(assets) / "apps/desktop/.vite/renderer/main_window"
    index = renderer / "index.html"
    if not index.is_file():
        raise AssemblyError("缺少原版 renderer 入口")
    pending = re.findall(r"""<script\b[^>]*\bsrc=["'](?:\.?/)?assets/([\w.-]+\.js)["']""",
                         index.read_text(encoding="utf-8"))
    imports = re.compile(rb"""(?:\bfrom\s*|\bimport\s*(?:\(\s*)?)["']\./([\w.-]+\.js)["']""")
    seen = set()
    files = plans = False
    while pending:
        name = pending.pop()
        if name in seen:
            continue
        seen.add(name)
        chunk = renderer / "assets" / name
        if chunk.is_symlink() or not chunk.is_file():
            continue
        data = chunk.read_bytes()
        files |= b"device-task-files" in data and b"/selfhost-web/device-files?task=" in data
        plans |= b"data-plan-id" in data and b"bot-group-plan" in data
        if files and plans:
            return
        pending.extend(path.decode("ascii") for path in imports.findall(data))
    raise AssemblyError("原版 renderer 缺少任务卡绑定或设备文件入口，请重新构建匹配的界面")


def _check_adapter_versions(root, assets, package):
    # New packages carry the exact Host adapter source set. The external build
    # must use these same bytes rather than silently enabling an unreviewed branch.
    version = (package.get("runtime") or {}).get("requiredFilesVersion")
    if version in (None, 1):
        return
    changed = []
    for relative in _adapters(version):
        installed = root / "current" / relative
        external = assets / relative
        if not installed.is_file() or not external.is_file() or _file_sha(installed) != _file_sha(external):
            changed.append(relative)
    if changed:
        raise AssemblyError("装配与安装包的 Host 适配器不一致：" + "、".join(changed))
    if version in (6, 7):
        _check_v6_renderer(assets)


def check_assets(assets, node_modules=None):
    report = _asset_report(assets, node_modules=node_modules)
    if report["missing"]:
        raise AssemblyError("原版 renderer 装配缺件：" + "、".join(report["missing"]))
    return report


def _package_manifest(root):
    current = Path(root).resolve() / "current"
    path = current / "manifest.json"
    if not path.is_file():
        raise AssemblyError(f"安装目录没有 current 包：{current}")
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as error:
        raise AssemblyError("current 包 manifest 损坏") from error
    if not isinstance(manifest, dict) or not manifest.get("version"):
        raise AssemblyError("current 包 manifest 无效")
    return manifest


def assemble(root, assets, assembly=None, node_modules=None, harness=None):
    root = Path(root).resolve()
    assets = Path(assets).resolve()
    report = check_assets(assets, node_modules=node_modules)
    package = _package_manifest(root)
    _check_adapter_versions(root, assets, package)
    bundled = (assets / "manifest.json").is_file()
    if bundled:
        asset_files = _verify_asset_tree(assets)
        # An installed offline bundle is already a complete Host/renderer tree.
        # Use it directly as --repo; only external node_modules and harness are links.
        assembly = assets
        if node_modules and not (assets / "node_modules").exists():
            os.symlink(str(Path(node_modules).resolve()), assets / "node_modules")
        if harness:
            target = assets / "apps" / "claude-code-bin"
            if not target.exists():
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                os.symlink(str(Path(harness).resolve().parent.parent), target)
        manifest = {
            "formatVersion": 2,
            "packageVersion": package.get("version"),
            "packageCommit": (package.get("source") or {}).get("commit"),
            "repo": str(assets),
            "assets": report["assets"],
            "nodeModules": report["nodeModules"],
            "harness": str(Path(harness).resolve()) if harness else None,
            "assetsCommit": report["commit"],
            "files": report["files"],
            "links": {"repo": str(assets),
                      "node_modules": str(Path(report["nodeModules"]).resolve()),
                      "harness": str(Path(harness).resolve()) if harness else None},
            "licenses": report["licenses"],
            "missing": [],
            "note": "Offline bundle used directly as the Host/renderer repo; node_modules and Claude harness are external.",
        }
        path = root / MANIFEST
        path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8")
        os.chmod(path, 0o600)
        return {"ok": True, "root": str(root), "assembly": str(assembly),
                "manifest": str(path), "version": manifest["packageVersion"],
                "assetsCommit": manifest["assetsCommit"],
                "files": len(manifest["files"]), "assetFiles": asset_files, "mode": "bundle"}
    assembly = Path(assembly).resolve() if assembly else root / ASSEMBLY
    if assembly.exists() and any(assembly.iterdir()):
        raise AssemblyError(f"装配目录已存在且非空：{assembly}")
    assembly.mkdir(mode=0o700, parents=True, exist_ok=True)
    links = _asset_links(assets, node_modules=node_modules, harness=harness)
    for name, target in links.items():
        destination = assembly / name
        destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.symlink(str(target), destination)
    manifest = {
        "formatVersion": 1,
        "packageVersion": package.get("version"),
        "packageCommit": (package.get("source") or {}).get("commit"),
        "assets": report["assets"],
        "nodeModules": report["nodeModules"],
        "harness": str(Path(harness).resolve()) if harness else None,
        "assetsCommit": report["commit"],
        "files": report["files"],
        "links": {name: str(target) for name, target in links.items()},
        "licenses": report["licenses"],
        "missing": [],
        "note": "Symlinks reference existing renderer/Host assets; no rebuild or node_modules copy.",
    }
    path = root / MANIFEST
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    os.chmod(path, 0o600)
    return {"ok": True, "root": str(root), "assembly": str(assembly),
            "manifest": str(path), "version": manifest["packageVersion"],
            "assetsCommit": manifest["assetsCommit"], "files": len(manifest["files"])}


def verify_assembly(root, assembly=None):
    root = Path(root).resolve()
    assembly = Path(assembly).resolve() if assembly else root / ASSEMBLY
    path = root / MANIFEST
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise AssemblyError(f"装配 manifest 不可读：{path}") from error
    if not isinstance(manifest, dict) or manifest.get("formatVersion") not in (1, 2):
        raise AssemblyError("装配 manifest 格式无效")
    if manifest.get("formatVersion") == 2:
        repo = Path(manifest.get("repo") or "")
        if not repo.is_dir():
            raise AssemblyError("装配 repo 不存在")
        assets = repo.resolve()
        if manifest.get("assetsCommit") != _asset_source_commit(assets):
            raise AssemblyError("装配资产源码版本已变化，请重新装配")
        asset_files = _verify_asset_tree(assets)
        _check_adapter_versions(root, assets, _package_manifest(root))
        missing, changed = [], []
        for relative, record in manifest["files"].items():
            target = repo / relative
            if record.get("kind") == "directory":
                actual = _tree_sha(target)
                if not target.is_dir():
                    missing.append(relative)
                elif actual != record.get("sha256"):
                    changed.append(relative)
            elif not target.is_file():
                missing.append(relative)
            elif (target.stat().st_size != record.get("size")
                  or _file_sha(target) != record.get("sha256")):
                changed.append(relative)
        if missing:
            raise AssemblyError("装配缺件：" + "、".join(missing))
        if changed:
            raise AssemblyError("装配摘要变化：" + "、".join(changed))
        return {"ok": True, "root": str(root), "assembly": str(repo),
                "version": manifest.get("packageVersion"),
                "assetsCommit": manifest.get("assetsCommit"),
                "files": len(manifest.get("files", {})),
                "assetFiles": asset_files, "mode": "bundle"}
    if set(manifest.get("files") or {}) != set(REQUIRED):
        raise AssemblyError("装配 manifest 文件清单不完整，请重新装配")
    assets_value = manifest.get("assets")
    if not isinstance(assets_value, str) or not Path(assets_value).is_absolute():
        raise AssemblyError("装配资产来源无效")
    assets = Path(assets_value).resolve()
    node_modules = manifest.get("nodeModules")
    harness = manifest.get("harness")
    links = _asset_links(assets, node_modules=node_modules, harness=harness)
    if manifest.get("links") != {name: str(target) for name, target in links.items()}:
        raise AssemblyError("装配 manifest 链接清单无效")
    for name, target in links.items():
        link = assembly / name
        if not link.is_symlink() or link.resolve() != target.resolve():
            raise AssemblyError("装配链接不匹配：" + name)
    if manifest.get("assetsCommit") != _asset_source_commit(assets):
        raise AssemblyError("装配资产源码版本已变化，请重新装配")
    _check_adapter_versions(root, assets, _package_manifest(root))
    missing, changed = [], []
    for relative, record in manifest["files"].items():
        target = assembly / relative
        if record.get("kind") == "directory":
            actual = _tree_sha(target)
            if not target.is_dir():
                missing.append(relative)
            elif actual != record.get("sha256"):
                changed.append(relative)
        elif not target.is_file():
            missing.append(relative)
        elif (target.stat().st_size != record.get("size")
              or _file_sha(target) != record.get("sha256")):
            changed.append(relative)
    if missing:
        raise AssemblyError("装配缺件：" + "、".join(missing))
    if changed:
        raise AssemblyError("装配摘要变化：" + "、".join(changed))
    return {"ok": True, "root": str(root), "assembly": str(assembly),
            "version": manifest.get("packageVersion"),
            "assetsCommit": manifest.get("assetsCommit"),
            "files": len(manifest.get("files", {}))}


def _launcher(root):
    return Path(root).resolve() / "current" / "selfhost" / "deploy" / "original-web.py"


def _run_launcher(root, assembly, command, profile, *arguments):
    launcher = _launcher(root)
    if not launcher.is_file():
        raise AssemblyError(f"当前包没有原版 Web 启动器：{launcher}")
    argv = [sys.executable, str(launcher), command, "--profile", str(profile)]
    if command == "start":
        argv += ["--repo", str(assembly),
                 "--backend-repo", str(Path(root).resolve() / "current")]
    argv += [*arguments, "--json"]
    process = subprocess.run(argv, capture_output=True, text=True, timeout=420)
    if process.returncode != 0:
        detail = (process.stderr or process.stdout).strip()
        raise AssemblyError(f"原版 Web {command} 失败（{process.returncode}）：{detail[-2000:]}")
    try:
        return json.loads(process.stdout)
    except ValueError as error:
        raise AssemblyError("原版 Web 未返回 JSON") from error


def _bundle_files(assets):
    assets = Path(assets).resolve()
    roots = ["apps/desktop/.vite/renderer/main_window", "apps/desktop/src",
             "apps/desktop/resources", "apps/host/src", "apps/web", "packages"]
    files = []
    excluded = {".git", "__pycache__", "node_modules", ".pytest_cache",
                ".mypy_cache", "__tests__", "tests", ".cache", ".turbo"}
    excluded_names = {".DS_Store", ".npmrc", ".netrc", ".git-credentials",
                      ".htpasswd", "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519"}
    excluded_suffixes = {".pem", ".key", ".p12", ".pfx", ".sqlite", ".sqlite3",
                         ".db", ".token", ".secret", ".log", ".env"}
    for root in roots:
        base = assets / root
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if not path.is_file() or path.is_symlink():
                continue
            relative = path.relative_to(assets)
            if any(part in excluded for part in relative.parts):
                continue
            if path.name in excluded_names or path.suffix in excluded_suffixes:
                continue
            if path.name == ".env" or (path.name.startswith(".env.") and path.name != ".env.example"):
                continue
            if path.name.endswith(".test.mjs") or path.name.endswith(".test.ts"):
                continue
            files.append(relative.as_posix())
    for relative in ("apps/host/package.json", "apps/desktop/package.json",
                     "apps/web/shim.js", "package.json", "LICENSE", "NOTICE"):
        if (assets / relative).is_file():
            files.append(relative)
    return sorted(set(files))


def _tar_info(name, size, mode, directory=False):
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


def _package_source_commit(path):
    if not path:
        return None
    manifest = _read_json_bundle(Path(path) / "manifest.json")
    if isinstance(manifest, dict):
        return (manifest.get("source") or {}).get("commit")
    return _git_commit(path)


def _commit_ok(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[0-9a-f]{40,64}", value))


def _bundle_manifest(assets, version, package_version, files, contents, adapter_source=None,
                     source_commit=None):
    return {
        "formatVersion": ASSET_FORMAT,
        "kind": "original-web-assets",
        "version": version,
        "packageVersion": package_version,
        "sourceCommit": source_commit or _git_commit(assets),
        "adapterSource": "preview-package" if adapter_source else "assets",
        "adapterSourceCommit": (_package_source_commit(adapter_source)
                                if adapter_source else _git_commit(assets)),
        "files": [{"path": relative, "size": len(contents[relative]),
                   "sha256": _sha256(contents[relative]),
                   "mode": 0o755 if (assets / relative).stat().st_mode & 0o111 else 0o644}
                  for relative in files],
        "licenses": {"LICENSE": "LICENSE", "NOTICE": "NOTICE"},
        "externalRuntime": ["node_modules/tsx", "Host workspace node_modules"],
        "note": "Contains renderer/Host source assets only; node_modules and Claude binaries are external.",
    }


def build_assets(assets, output, version, package_version, adapter_source=None,
                 source_commit=None):
    assets = Path(assets).resolve()
    if not assets.is_dir():
        raise AssemblyError(f"资产目录不存在：{assets}")
    files = _bundle_files(assets)
    required = {"apps/desktop/.vite/renderer/main_window/index.html",
                "apps/host/src/main.ts", "apps/host/src/loaders/register-raw.mjs",
                "apps/host/package.json", "apps/desktop/package.json",
                "apps/web/shim.js", "packages/lizi-mcps/src/index.ts",
                "apps/desktop/src/main/provider-import/local/sourceEnvironment.ts",
                "LICENSE", "NOTICE"}
    missing = sorted(required - set(files))
    if missing:
        raise AssemblyError("离线资产附包缺件：" + "、".join(missing))
    contents = {relative: (assets / relative).read_bytes() for relative in files}
    if adapter_source:
        adapter_source = Path(adapter_source).resolve()
        manifest = _read_json_bundle(adapter_source / "manifest.json") or {}
        contract = (manifest.get("runtime") or {}).get("requiredFilesVersion")
        adapters = V5_ADAPTER_FILES if contract in (None, 1) else _adapters(contract)
        if contract in (6, 7):
            missing = sorted(set(adapters) - contents.keys())
            if missing:
                raise AssemblyError(f"离线资产附包缺少 v{contract} 适配器：" + "、".join(missing))
            _check_v6_renderer(assets)
        for relative in adapters:
            if relative in contents:
                source = adapter_source / relative
                if not source.is_file():
                    raise AssemblyError(f"适配器来源缺少：{relative}")
                contents[relative] = source.read_bytes()
    source_commit = source_commit or _git_commit(assets)
    adapter_commit = _package_source_commit(adapter_source) if adapter_source else _git_commit(assets)
    if not _commit_ok(source_commit):
        raise AssemblyError("无法确定资产源码 commit；请显式提供 --source-commit")
    if not _commit_ok(adapter_commit):
        raise AssemblyError("无法确定适配器来源 commit")
    manifest = _bundle_manifest(assets, version, package_version, files, contents,
                                adapter_source=adapter_source,
                                source_commit=source_commit)
    manifest_bytes = (json.dumps(manifest, ensure_ascii=False, indent=2,
                                 sort_keys=True) + "\n").encode("utf-8")
    sums = "".join(f"{record['sha256']}  {record['path']}\n" for record in manifest["files"])
    sums += f"{_sha256(manifest_bytes)}  manifest.json\n"
    output = Path(output)
    output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = output.with_name(output.name + ".tmp")
    try:
        with temporary.open("wb") as raw:
            with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as compressed:
                with tarfile.open(fileobj=compressed, mode="w",
                                  format=tarfile.PAX_FORMAT) as archive:
                    prefix = f"{ASSET_PACKAGE}-{version}"
                    archive.addfile(_tar_info(prefix, 0, 0o755, True))
                    archive.addfile(_tar_info(prefix + "/manifest.json", len(manifest_bytes), 0o644),
                                    io.BytesIO(manifest_bytes))
                    archive.addfile(_tar_info(prefix + "/SHA256SUMS", len(sums.encode()), 0o644),
                                    io.BytesIO(sums.encode()))
                    for relative in files:
                        data = contents[relative]
                        archive.addfile(
                            _tar_info(prefix + "/" + relative, len(data),
                                      _bundle_file_mode(assets / relative)), io.BytesIO(data))
        os.chmod(temporary, 0o600)
        os.replace(temporary, output)
    finally:
        temporary.unlink(missing_ok=True)
    digest = _file_sha(output)
    (output.with_name(output.name + ".sha256")).write_text(f"{digest}  {output.name}\n")
    return {"ok": True, "archive": str(output), "sha256": digest,
            "bytes": output.stat().st_size, "version": version,
            "packageVersion": package_version, "sourceCommit": manifest["sourceCommit"],
            "files": len(files)}


def _bundle_file_mode(path):
    return 0o755 if Path(path).stat().st_mode & 0o111 else 0o644


def _asset_relative(value, allow_reserved=False):
    if (not isinstance(value, str) or not value or "\\" in value
            or "\x00" in value or any(ord(char) < 0x20 for char in value)):
        raise AssemblyError("资产附包路径无效")
    parts = value.split("/")
    relative = Path(value)
    if (relative.is_absolute() or value.startswith("/") or value.endswith("/")
            or any(part in ("", ".", "..") for part in parts)):
        raise AssemblyError("资产附包路径非法")
    normalized = relative.as_posix()
    if not allow_reserved and normalized in ("manifest.json", "SHA256SUMS"):
        raise AssemblyError("资产附包清单包含保留路径")
    return normalized


def _asset_mode(value):
    if type(value) is not int or value not in (0o644, 0o755):
        raise AssemblyError("资产附包 mode 无效")
    return value


def verify_assets(archive):
    archive = Path(archive).resolve()
    if not archive.is_file():
        raise AssemblyError(f"找不到离线资产附包：{archive}")
    if archive.stat().st_size > 512 * 1024 * 1024:
        raise AssemblyError("离线资产附包过大")
    try:
        with tarfile.open(archive, mode="r:gz") as tar:
            members = tar.getmembers()
            names = [member.name for member in members]
            if len(names) != len(set(names)):
                raise AssemblyError("资产附包成员重复")
            roots = {name.split("/", 1)[0] for name in names}
            if len(roots) != 1:
                raise AssemblyError("资产附包顶层目录不唯一")
            root = roots.pop()
            manifest_name = f"{root}/manifest.json"
            sums_name = f"{root}/SHA256SUMS"
            if names.count(manifest_name) != 1 or names.count(sums_name) != 1:
                raise AssemblyError("资产附包缺少唯一 manifest/SHA256SUMS")
            manifest_member = tar.getmember(manifest_name)
            sums_member = tar.getmember(sums_name)
            if (not manifest_member.isfile() or manifest_member.mode != 0o644
                    or not sums_member.isfile() or sums_member.mode != 0o644):
                raise AssemblyError("资产附包 manifest/SHA256SUMS 类型或 mode 无效")
            stream = tar.extractfile(manifest_name)
            if stream is None:
                raise AssemblyError("资产附包 manifest 不可读")
            manifest_bytes = stream.read()
            manifest = json.loads(manifest_bytes.decode("utf-8"))
            if (not isinstance(manifest, dict)
                    or manifest.get("kind") != "original-web-assets"
                    or manifest.get("formatVersion") != ASSET_FORMAT):
                raise AssemblyError("资产附包 manifest 格式无效")
            version = manifest.get("version")
            if root != f"{ASSET_PACKAGE}-{version}":
                raise AssemblyError("资产附包目录与版本不一致")
            if not _commit_ok(manifest.get("sourceCommit")):
                raise AssemblyError("资产附包 sourceCommit 无效")
            if not _commit_ok(manifest.get("adapterSourceCommit")):
                raise AssemblyError("资产附包 adapterSourceCommit 无效")
            adapter_source = manifest.get("adapterSource")
            if adapter_source not in ("preview-package", "assets"):
                raise AssemblyError("资产附包 adapterSource 无效")
            if (adapter_source == "assets"
                    and manifest.get("adapterSourceCommit") != manifest.get("sourceCommit")):
                raise AssemblyError("资产附包 assets 适配器 commit 与源码不一致")
            records = manifest.get("files")
            if not isinstance(records, list) or not records:
                raise AssemblyError("资产附包文件清单为空")
            by_path = {}
            expected_names = {root, manifest_name, sums_name}
            for record in records:
                if not isinstance(record, dict):
                    raise AssemblyError("资产附包清单记录无效")
                relative = _asset_relative(record.get("path"))
                if relative in by_path:
                    raise AssemblyError("资产附包 manifest 路径重复")
                mode = _asset_mode(record.get("mode"))
                by_path[relative] = (record, mode)
                expected_names.add(f"{root}/{relative}")
            if set(names) != expected_names:
                raise AssemblyError("资产附包包含清单之外或缺失的成员")
            root_member = tar.getmember(root)
            if not root_member.isdir() or root_member.mode != 0o755:
                raise AssemblyError("资产附包顶层目录 mode 无效")
            sums_stream = tar.extractfile(sums_name)
            if sums_stream is None:
                raise AssemblyError("资产附包 SHA256SUMS 不可读")
            sums_map = {}
            for line in sums_stream.read().decode("utf-8").splitlines():
                parts = line.split("  ", 1)
                if len(parts) != 2 or not re.fullmatch(r"[0-9a-f]{64}", parts[0]):
                    raise AssemblyError("资产附包 SHA256SUMS 格式无效")
                relative = _asset_relative(parts[1], allow_reserved=True)
                if relative in sums_map:
                    raise AssemblyError("资产附包 SHA256SUMS 路径重复")
                sums_map[relative] = parts[0]
            if set(sums_map) != set(by_path) | {"manifest.json"}:
                raise AssemblyError("资产附包 SHA256SUMS 与清单不一致")
            if sums_map["manifest.json"] != _sha256(manifest_bytes):
                raise AssemblyError("资产附包 manifest SHA256SUMS 校验失败")
            for relative, (record, mode) in by_path.items():
                member = tar.getmember(f"{root}/{relative}")
                if not member.isfile() or member.mode != mode:
                    raise AssemblyError(f"资产附包成员类型/mode 不符：{relative}")
                data_stream = tar.extractfile(member)
                data = data_stream.read() if data_stream else b""
                if len(data) != record.get("size") or _sha256(data) != record.get("sha256"):
                    raise AssemblyError(f"资产文件校验失败：{relative}")
                if sums_map[relative] != record.get("sha256"):
                    raise AssemblyError(f"资产 SHA256SUMS 校验失败：{relative}")
            return manifest, _file_sha(archive), archive
    except (tarfile.TarError, OSError, EOFError, ValueError, KeyError) as error:
        if isinstance(error, AssemblyError):
            raise
        raise AssemblyError(f"损坏或不可读的资产附包：{type(error).__name__}") from error


def _verify_asset_tree(assets):
    """Verify every installed bundle file against its manifest and SHA256SUMS."""
    assets = Path(assets).resolve()
    manifest_path = assets / "manifest.json"
    sums_path = assets / "SHA256SUMS"
    try:
        manifest_bytes = manifest_path.read_bytes()
        manifest = json.loads(manifest_bytes.decode("utf-8"))
    except (OSError, ValueError) as error:
        raise AssemblyError("已安装资产 manifest 不可读") from error
    if (not isinstance(manifest, dict)
            or manifest.get("kind") != "original-web-assets"
            or manifest.get("formatVersion") != ASSET_FORMAT):
        raise AssemblyError("已安装资产 manifest 格式无效")
    if not _commit_ok(manifest.get("sourceCommit")):
        raise AssemblyError("已安装资产 sourceCommit 无效")
    if not _commit_ok(manifest.get("adapterSourceCommit")):
        raise AssemblyError("已安装资产 adapterSourceCommit 无效")
    adapter_source = manifest.get("adapterSource")
    if adapter_source not in ("preview-package", "assets"):
        raise AssemblyError("已安装资产 adapterSource 无效")
    if (adapter_source == "assets"
            and manifest.get("adapterSourceCommit") != manifest.get("sourceCommit")):
        raise AssemblyError("已安装资产适配器 commit 与源码不一致")
    records = manifest.get("files")
    if not isinstance(records, list) or not records:
        raise AssemblyError("已安装资产文件清单为空")
    by_path = {}
    for record in records:
        if not isinstance(record, dict):
            raise AssemblyError("已安装资产清单记录无效")
        relative = _asset_relative(record.get("path"))
        if relative in by_path:
            raise AssemblyError("已安装资产 manifest 路径重复")
        by_path[relative] = (record, _asset_mode(record.get("mode")))
    try:
        sums_lines = sums_path.read_text(encoding="utf-8").splitlines()
    except OSError as error:
        raise AssemblyError("已安装资产 SHA256SUMS 不可读") from error
    sums_map = {}
    for line in sums_lines:
        parts = line.split("  ", 1)
        if len(parts) != 2 or not re.fullmatch(r"[0-9a-f]{64}", parts[0]):
            raise AssemblyError("已安装资产 SHA256SUMS 格式无效")
        relative = _asset_relative(parts[1], allow_reserved=True)
        if relative in sums_map:
            raise AssemblyError("已安装资产 SHA256SUMS 路径重复")
        sums_map[relative] = parts[0]
    if set(sums_map) != set(by_path) | {"manifest.json"}:
        raise AssemblyError("已安装资产 SHA256SUMS 与清单不一致")
    if sums_map["manifest.json"] != _sha256(manifest_bytes):
        raise AssemblyError("已安装资产 manifest SHA256SUMS 校验失败")
    missing, changed = [], []
    for relative, (record, mode) in by_path.items():
        target = assets / relative
        if target.is_symlink() or not target.is_file():
            missing.append(relative)
            continue
        actual_mode = target.stat().st_mode & 0o777
        if (target.stat().st_size != record.get("size")
                or actual_mode != mode
                or _file_sha(target) != record.get("sha256")):
            changed.append(relative)
        elif sums_map[relative] != record.get("sha256"):
            changed.append(relative)
    if missing:
        raise AssemblyError("已安装资产缺件：" + "、".join(missing[:20]))
    if changed:
        raise AssemblyError("已安装资产摘要/mode 变化：" + "、".join(changed[:20]))
    return len(by_path)


def install_assets(archive, root, node_modules=None):
    manifest, digest, archive = verify_assets(archive)
    root = Path(root).resolve()
    package = _package_manifest(root)
    if package.get("version") != manifest.get("packageVersion"):
        raise AssemblyError(
            f"资产附包版本 {manifest.get('packageVersion')} 与当前包 {package.get('version')} 不匹配")
    package_commit = (package.get("source") or {}).get("commit")
    if manifest.get("adapterSourceCommit") != package_commit:
        raise AssemblyError("资产附包适配器来源与当前包源码 commit 不一致")
    destination = root / "original-web-assets"
    if destination.exists() and any(destination.iterdir()):
        raise AssemblyError(f"资产目录已存在且非空：{destination}")
    temporary = root / (".original-web-assets." + os.urandom(4).hex())
    temporary.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        top = f"{ASSET_PACKAGE}-{manifest['version']}"
        with tarfile.open(archive, mode="r:gz") as tar:
            for record in manifest["files"]:
                relative = record["path"]
                member = tar.getmember(f"{top}/{relative}")
                stream = tar.extractfile(member)
                data = stream.read() if stream else b""
                target = (temporary / relative).resolve()
                if not target.is_relative_to(temporary.resolve()):
                    raise AssemblyError("资产附包路径越界")
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, record["mode"])
                try:
                    with os.fdopen(descriptor, "wb") as output:
                        output.write(data)
                finally:
                    os.chmod(target, record["mode"])
            for name in ("manifest.json", "SHA256SUMS"):
                stream = tar.extractfile(f"{top}/{name}")
                target = temporary / name
                target.write_bytes(stream.read() if stream else b"")
                os.chmod(target, 0o600)
        asset_files = _verify_asset_tree(temporary)
        if node_modules:
            external = Path(node_modules).resolve()
            if not (external / "tsx").exists():
                raise AssemblyError(f"外部 node_modules 缺少 tsx：{external}")
            os.symlink(str(external), temporary / "node_modules")
            workspace = external.parent
            for app in ("host", "desktop"):
                app_modules = workspace / "apps" / app / "node_modules"
                target = temporary / "apps" / app / "node_modules"
                if app_modules.is_dir() and target.parent.is_dir() and not target.exists():
                    os.symlink(str(app_modules), target)
        if destination.exists():
            destination.rmdir()
        os.replace(temporary, destination)
    except BaseException:
        shutil.rmtree(temporary, ignore_errors=True)
        raise
    return {"ok": True, "root": str(root), "assets": str(destination),
            "version": manifest["version"], "packageVersion": manifest["packageVersion"],
            "sha256": digest, "bytes": archive.stat().st_size,
            "files": len(manifest["files"]), "assetFiles": asset_files}
def command_check(args):
    report = _asset_report(args.assets)
    result = {"ok": not report["missing"], **report}
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if not report["missing"] else 2


def command_bundle_build(args):
    result = build_assets(args.assets, args.output, args.version, args.package_version,
                          adapter_source=args.adapter_source,
                          source_commit=args.source_commit)
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def command_bundle_verify(args):
    try:
        manifest, digest, archive = verify_assets(args.archive)
    except AssemblyError as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False, indent=2))
        return 2
    print(json.dumps({"ok": True, "archive": str(archive), "sha256": digest,
                      "version": manifest.get("version"),
                      "packageVersion": manifest.get("packageVersion"),
                      "sourceCommit": manifest.get("sourceCommit"),
                      "files": len(manifest.get("files", []))},
                     ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def command_install_assets(args):
    try:
        result = install_assets(args.archive, args.root, args.node_modules)
    except AssemblyError as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False, indent=2))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def command_assemble(args):
    result = assemble(args.root, args.assets, args.assembly,
                      node_modules=args.node_modules, harness=args.harness)
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def command_verify(args):
    try:
        result = verify_assembly(args.root, args.assembly)
    except AssemblyError as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False, indent=2))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def command_launcher(command):
    def handler(args):
        root = Path(args.root).resolve()
        assembly = Path(args.assembly).resolve() if args.assembly else root / ASSEMBLY
        try:
            # Changed/missing assets must block start, never prevent an operator
            # from inspecting or stopping an already-running owned process.
            if command == "start":
                verified = verify_assembly(root, assembly)
                assembly = Path(verified.get("assembly") or assembly)
            options = []
            if command == "start":
                if args.link_harness:
                    options.append("--link-harness")
                if args.local_mode:
                    options.append("--local-mode")
                if args.local_model_catalog:
                    options.extend(["--local-model-catalog", args.local_model_catalog])
            result = _run_launcher(root, assembly, command, args.profile, *options)
        except AssemblyError as error:
            print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False, indent=2))
            return 2
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    return handler


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    bundle_build = sub.add_parser("bundle-build")
    bundle_build.add_argument("--assets", required=True)
    bundle_build.add_argument("--output", required=True)
    bundle_build.add_argument("--version", required=True)
    bundle_build.add_argument("--package-version", required=True)
    bundle_build.add_argument("--adapter-source", default=None)
    bundle_build.add_argument("--source-commit", default=None)
    bundle_build.add_argument("--json", action="store_true")
    bundle_build.set_defaults(handler=command_bundle_build)
    bundle_verify = sub.add_parser("bundle-verify")
    bundle_verify.add_argument("--archive", required=True)
    bundle_verify.add_argument("--json", action="store_true")
    bundle_verify.set_defaults(handler=command_bundle_verify)
    install_assets_parser = sub.add_parser("install-assets")
    install_assets_parser.add_argument("--archive", required=True)
    install_assets_parser.add_argument("--root", required=True)
    install_assets_parser.add_argument("--node-modules", default=None)
    install_assets_parser.add_argument("--json", action="store_true")
    install_assets_parser.set_defaults(handler=command_install_assets)

    check = sub.add_parser("check")
    check.add_argument("--assets", required=True)
    check.add_argument("--json", action="store_true")
    check.set_defaults(handler=command_check)
    assembly = sub.add_parser("assemble")
    assembly.add_argument("--root", required=True)
    assembly.add_argument("--assets", required=True)
    assembly.add_argument("--node-modules", default=None)
    assembly.add_argument("--harness", default=None)
    assembly.add_argument("--assembly", default=None)
    assembly.add_argument("--json", action="store_true")
    assembly.set_defaults(handler=command_assemble)
    verify = sub.add_parser("verify")
    verify.add_argument("--root", required=True)
    verify.add_argument("--assembly", default=None)
    verify.add_argument("--json", action="store_true")
    verify.set_defaults(handler=command_verify)
    for name in ("start", "status", "stop"):
        command = sub.add_parser(name)
        command.add_argument("--root", required=True)
        command.add_argument("--profile", required=True)
        command.add_argument("--assembly", default=None)
        if name == "start":
            command.add_argument("--link-harness", action="store_true")
            command.add_argument("--local-mode", action="store_true")
            command.add_argument("--local-model-catalog", metavar="FILE")
        command.add_argument("--json", action="store_true")
        command.set_defaults(handler=command_launcher(name))
    args = parser.parse_args(argv)
    return args.handler(args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except AssemblyError as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False, indent=2))
        sys.exit(2)
