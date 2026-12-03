"""Focused acceptance for offline original-Web asset archive integrity.

Builds a tiny synthetic asset tree (no renderer binary, no credentials) and
exercises exact member sets, duplicate records, modes, SHA256SUMS, paths and
atomic install cleanup. Run with the backend venv Python.
"""
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
MODULE_PATH = ROOT / "selfhost" / "deploy" / "preview_original_web.py"
SPEC = importlib.util.spec_from_file_location("preview_original_web_under_test", MODULE_PATH)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def sha256(value):
    return hashlib.sha256(value).hexdigest()


class AssetBundleTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(prefix="cindy-asset-bundle-")
        self.addCleanup(self.folder.cleanup)
        self.base = Path(self.folder.name)
        self.assets = self.base / "assets"
        self._write_asset_tree()
        self.pkg = self.base / "package"
        self.pkg.mkdir()
        for relative in MODULE.ADAPTER_FILES:
            path = self.pkg / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("// synthetic adapter\n", encoding="utf-8")
        (self.pkg / "manifest.json").write_text(json.dumps({
            "version": "0.1.0-test",
            "source": {"commit": "b" * 40},
        }), encoding="utf-8")
        self.archive = self.base / "bundle.tar.gz"
        self.source_commit = "a" * 40

    def _write(self, relative, data):
        path = self.assets / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, str):
            data = data.encode()
        path.write_bytes(data)

    def _write_asset_tree(self):
        self._write("apps/desktop/.vite/renderer/main_window/index.html", "<html></html>")
        self._write("apps/host/src/main.ts", "console.log('host');")
        self._write("apps/host/src/loaders/register-raw.mjs", "export {};\n")
        self._write("apps/host/package.json", '{"name":"host"}')
        self._write("apps/desktop/package.json", '{"name":"desktop"}')
        self._write("apps/web/shim.js", "export {};\n")
        self._write("packages/lizi-mcps/src/index.ts", "export {};\n")
        self._write("apps/desktop/src/main/provider-import/local/sourceEnvironment.ts", "export const x = 1;\n")
        self._write("LICENSE", "test license\n")
        self._write("NOTICE", "test notice\n")
        self._write(".env", "SECRET=must-not-ship\n")
        self._write("id_rsa", "private key must not ship\n")
        self._write("apps/host/src/__tests__/private.test.ts", "secret")
        self._write("apps/host/src/private.pem", "private")

    def build(self):
        result = MODULE.build_assets(
            self.assets, self.archive, "0.1.0-test+web-assets", "0.1.0-test",
            adapter_source=self.pkg, source_commit=self.source_commit)
        self.assertTrue(result["ok"], result)
        return result

    def verify(self):
        return MODULE.verify_assets(self.archive)

    def _rewrite(self, destination, manifest_mutator=None, sums_mutator=None,
                 member_mutator=None, extra=None, skip=None):
        with tarfile.open(self.archive, "r:gz") as source:
            members = source.getmembers()
            top = members[0].name.split("/", 1)[0]
            manifest = json.loads(source.extractfile(f"{top}/manifest.json").read())
            sums = source.extractfile(f"{top}/SHA256SUMS").read()
            if manifest_mutator:
                manifest_mutator(manifest)
            manifest_bytes = (json.dumps(manifest, ensure_ascii=False, indent=2,
                                         sort_keys=True) + "\n").encode()
            if sums_mutator:
                sums = sums_mutator(sums, manifest_bytes)
            with tarfile.open(destination, "w:gz", format=tarfile.PAX_FORMAT) as target:
                for member in members:
                    if skip and member.name == skip:
                        continue
                    if member.name == f"{top}/manifest.json":
                        payload = manifest_bytes
                    elif member.name == f"{top}/SHA256SUMS":
                        payload = sums
                    else:
                        payload = source.extractfile(member).read() if member.isfile() else None
                    info = tarfile.TarInfo(member.name)
                    info.mode = member.mode
                    info.mtime = 0
                    info.uid = info.gid = 0
                    info.uname = info.gname = ""
                    if member.isdir():
                        info.type = tarfile.DIRTYPE
                        info.size = 0
                    else:
                        info.type = tarfile.REGTYPE
                        info.size = len(payload)
                    if member_mutator:
                        member_mutator(info)
                    target.addfile(info, io.BytesIO(payload) if payload is not None else None)
                if extra:
                    name, payload = extra
                    info = tarfile.TarInfo(f"{top}/{name}")
                    info.mode = 0o644
                    info.size = len(payload)
                    target.addfile(info, io.BytesIO(payload))

    def expect_failure(self, archive, needle):
        with self.assertRaises(MODULE.AssemblyError) as caught:
            MODULE.verify_assets(archive)
        self.assertIn(needle, str(caught.exception))

    def test_v6_requires_the_runtime_control_adapter_in_assets(self):
        manifest = self.pkg / "manifest.json"
        data = json.loads(manifest.read_text())
        for name in MODULE.V5_ADAPTER_FILES:
            self._write(name, "// old adapter")
        data["runtime"] = {"requiredFilesVersion": 5}
        manifest.write_text(json.dumps(data))
        self.build()
        data["runtime"]["requiredFilesVersion"] = 6
        manifest.write_text(json.dumps(data))
        with self.assertRaisesRegex(MODULE.AssemblyError, "selfhost-runtime-control"):
            self.build()
        self._write("apps/web/selfhost-runtime-control.js", "// asset copy")
        with self.assertRaisesRegex(MODULE.AssemblyError, "server.mjs"):
            self.build()
        self._write("apps/host/src/server.mjs", "// old server")
        with self.assertRaisesRegex(MODULE.AssemblyError, "renderer"):
            self.build()
        root = "apps/desktop/.vite/renderer/main_window/"
        self._write(root + "index.html", '<script src="/assets/main.js"></script>')
        self._write(root + "assets/main.js", '"device-task-files";"/selfhost-web/device-files?task=";'
                    '"bot-group-plan";"data-plan-id"')
        self.build()
        manifest, _, _ = self.verify()
        hashes = {row["path"]: row["sha256"] for row in manifest["files"]}
        for name in ("apps/web/selfhost-runtime-control.js", "apps/host/src/server.mjs"):
            self.assertEqual(hashes[name], sha256((self.pkg / name).read_bytes()))

        data["runtime"]["requiredFilesVersion"] = 7
        manifest = self.pkg / "manifest.json"
        manifest.write_text(json.dumps(data))
        with self.assertRaisesRegex(MODULE.AssemblyError, "service.mjs"):
            self.build()
        for name in set(MODULE.ADAPTER_FILES) - set(MODULE.V6_ADAPTER_FILES):
            self._write(name, "// external Host")
        self.build()
        manifest, _, _ = self.verify()
        hashes = {row["path"]: row["sha256"] for row in manifest["files"]}
        for name in MODULE.ADAPTER_FILES:
            self.assertEqual(hashes[name], sha256((self.pkg / name).read_bytes()))

    def test_valid_bundle_and_private_files_excluded(self):
        result = self.build()
        manifest, digest, _ = self.verify()
        paths = [row["path"] for row in manifest["files"]]
        self.assertNotIn(".env", paths)
        self.assertNotIn("id_rsa", paths)
        self.assertFalse(any("__tests__" in path for path in paths))
        self.assertFalse(any(path.endswith(".pem") for path in paths))
        self.assertEqual(manifest["sourceCommit"], self.source_commit)
        self.assertEqual(manifest["adapterSourceCommit"], "b" * 40)
        self.assertEqual(digest, sha256(self.archive.read_bytes()))
        self.assertEqual(result["files"], len(paths))

    def test_extra_member_rejected(self):
        self.build()
        target = self.base / "extra.tar.gz"
        self._rewrite(target, extra=("harmless-extra.txt", b"hello"))
        self.expect_failure(target, "清单之外")

    def test_duplicate_manifest_record_rejected(self):
        self.build()
        target = self.base / "duplicate.tar.gz"
        def mutate(manifest):
            manifest["files"].append(dict(manifest["files"][0]))
        self._rewrite(target, manifest_mutator=mutate)
        self.expect_failure(target, "路径重复")

    def test_mode_tamper_rejected(self):
        self.build()
        target = self.base / "mode.tar.gz"
        def mutate(member):
            if member.name.endswith("/LICENSE"):
                member.mode = 0o600
        self._rewrite(target, member_mutator=mutate)
        self.expect_failure(target, "mode")

    def test_sha256sums_tamper_rejected(self):
        self.build()
        target = self.base / "sums.tar.gz"
        def mutate(sums, _manifest_bytes):
            text = sums.decode()
            lines = text.splitlines()
            lines[0] = "0" * 64 + lines[0][64:]
            return ("\n".join(lines) + "\n").encode()
        self._rewrite(target, sums_mutator=mutate)
        self.expect_failure(target, "SHA256SUMS")

    def test_manifest_commit_tamper_rejected(self):
        self.build()
        target = self.base / "commit.tar.gz"
        def mutate(manifest):
            manifest["adapterSourceCommit"] = "not-a-commit"
        self._rewrite(target, manifest_mutator=mutate)
        self.expect_failure(target, "adapterSourceCommit")

    def test_source_commit_tamper_rejected(self):
        self.build()
        target = self.base / "source-commit.tar.gz"
        def mutate(manifest):
            manifest["sourceCommit"] = "0" * 40
        self._rewrite(target, manifest_mutator=mutate)
        # A syntactically valid but changed source commit is still checked
        # against the manifest hash through SHA256SUMS.
        self.expect_failure(target, "SHA256SUMS")

    def test_illegal_path_rejected(self):
        self.build()
        for name, path in (("traversal", "../escape"), ("absolute", "/tmp/escape"),
                           ("backslash", "apps\\escape")):
            target = self.base / f"path-{name}.tar.gz"
            def mutate(manifest, value=path):
                manifest["files"][0]["path"] = value
            self._rewrite(target, manifest_mutator=mutate)
            self.expect_failure(target, "路径")

    def test_manifest_mode_tamper_rejected(self):
        self.build()
        target = self.base / "manifest-mode.tar.gz"
        def mutate(member):
            if member.name.endswith("/manifest.json"):
                member.mode = 0o600
        self._rewrite(target, member_mutator=mutate)
        self.expect_failure(target, "mode")

    def test_missing_member_rejected(self):
        self.build()
        target = self.base / "missing.tar.gz"
        with tarfile.open(self.archive, "r:gz") as source:
            top = source.getmembers()[0].name.split("/", 1)[0]
        self._rewrite(target, skip=f"{top}/LICENSE")
        self.expect_failure(target, "缺失")

    def _package_root(self):
        root = self.base / "installed"
        current = root / "current"
        current.mkdir(parents=True)
        (current / "manifest.json").write_text(json.dumps({
            "version": "0.1.0-test", "source": {"commit": "b" * 40},
        }), encoding="utf-8")
        return root

    def test_install_atomic_cleanup(self):
        self.build()
        root = self._package_root()
        bad_modules = self.base / "bad-modules"
        bad_modules.mkdir()
        with self.assertRaises(MODULE.AssemblyError):
            MODULE.install_assets(self.archive, root, node_modules=bad_modules)
        self.assertFalse((root / "original-web-assets").exists())
        self.assertEqual(list(root.glob(".original-web-assets.*")), [])

    def test_installed_tree_tamper_rejected(self):
        self.build()
        root = self._package_root()
        modules = self.base / "good-modules"
        (modules / "tsx").mkdir(parents=True)
        MODULE.install_assets(self.archive, root, node_modules=modules)
        target = root / "original-web-assets" / "LICENSE"
        target.write_text("changed\n", encoding="utf-8")
        with self.assertRaises(MODULE.AssemblyError) as caught:
            MODULE._verify_asset_tree(root / "original-web-assets")
        self.assertIn("摘要", str(caught.exception))

    def test_install_version_and_adapter_mismatch_rejected(self):
        self.build()
        root = self._package_root()
        (root / "current" / "manifest.json").write_text(json.dumps({
            "version": "0.1.0-test", "source": {"commit": "c" * 40},
        }), encoding="utf-8")
        modules = self.base / "good-modules"
        (modules / "tsx").mkdir(parents=True)
        with self.assertRaises(MODULE.AssemblyError):
            MODULE.install_assets(self.archive, root, node_modules=modules)
        self.assertFalse((root / "original-web-assets").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
