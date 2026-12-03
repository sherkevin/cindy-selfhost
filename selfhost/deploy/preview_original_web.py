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
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
ASSEMBLY = "original-web-repo"
MANIFEST = "original-web-assembly.json"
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
ADAPTER_FILES = V3_ADAPTER_FILES + ("apps/host/src/selfhost-web-worktree.mjs",)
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
) + ADAPTER_FILES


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


def _asset_report(assets):
    assets = Path(assets).resolve()
    missing = []
    files = {}
    for relative in REQUIRED:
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
    return {"assets": str(assets), "commit": _git_commit(assets),
            "missing": missing, "files": files,
            "licenses": {"LICENSE": str(assets / "LICENSE"),
                         "NOTICE": str(assets / "NOTICE")}}


def _asset_links(assets):
    return {name: assets / name for name in ("apps", "node_modules", "package.json", "LICENSE", "NOTICE")}


def _check_adapter_versions(root, assets, package):
    # New packages carry the exact Host adapter source set. The external build
    # must use these same bytes rather than silently enabling an unreviewed branch.
    version = (package.get("runtime") or {}).get("requiredFilesVersion")
    if version not in (2, 3, 4):
        return
    changed = []
    for relative in (ADAPTER_FILES if version == 4 else V3_ADAPTER_FILES):
        installed = root / "current" / relative
        external = assets / relative
        if not installed.is_file() or not external.is_file() or _file_sha(installed) != _file_sha(external):
            changed.append(relative)
    if changed:
        raise AssemblyError("装配与安装包的 Host 适配器不一致：" + "、".join(changed))


def check_assets(assets):
    report = _asset_report(assets)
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


def assemble(root, assets, assembly=None):
    root = Path(root).resolve()
    assets = Path(assets).resolve()
    report = check_assets(assets)
    package = _package_manifest(root)
    _check_adapter_versions(root, assets, package)
    assembly = Path(assembly).resolve() if assembly else root / ASSEMBLY
    if assembly.exists() and any(assembly.iterdir()):
        raise AssemblyError(f"装配目录已存在且非空：{assembly}")
    assembly.mkdir(mode=0o700, parents=True, exist_ok=True)
    links = _asset_links(assets)
    for name, target in links.items():
        os.symlink(str(target), assembly / name)
    manifest = {
        "formatVersion": 1,
        "packageVersion": package.get("version"),
        "packageCommit": (package.get("source") or {}).get("commit"),
        "assets": report["assets"],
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
    if not isinstance(manifest, dict) or manifest.get("formatVersion") != 1:
        raise AssemblyError("装配 manifest 格式无效")
    if set(manifest.get("files") or {}) != set(REQUIRED):
        raise AssemblyError("装配 manifest 文件清单不完整，请重新装配")
    assets_value = manifest.get("assets")
    if not isinstance(assets_value, str) or not Path(assets_value).is_absolute():
        raise AssemblyError("装配资产来源无效")
    assets = Path(assets_value).resolve()
    links = _asset_links(assets)
    if manifest.get("links") != {name: str(target) for name, target in links.items()}:
        raise AssemblyError("装配 manifest 链接清单无效")
    for name, target in links.items():
        link = assembly / name
        if not link.is_symlink() or link.resolve() != target.resolve():
            raise AssemblyError("装配链接不匹配：" + name)
    if manifest.get("assetsCommit") != _git_commit(assets):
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


def command_check(args):
    report = _asset_report(args.assets)
    result = {"ok": not report["missing"], **report}
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if not report["missing"] else 2


def command_assemble(args):
    result = assemble(args.root, args.assets, args.assembly)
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
                verify_assembly(root, assembly)
            result = _run_launcher(root, assembly, command, args.profile,
                                   *([] if command == "stop" or command == "status"
                                     else (["--link-harness"] if args.link_harness else [])))
        except AssemblyError as error:
            print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False, indent=2))
            return 2
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    return handler


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check")
    check.add_argument("--assets", required=True)
    check.add_argument("--json", action="store_true")
    check.set_defaults(handler=command_check)
    assembly = sub.add_parser("assemble")
    assembly.add_argument("--root", required=True)
    assembly.add_argument("--assets", required=True)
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
