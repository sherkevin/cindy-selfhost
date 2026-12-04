"""Targeted runtime-manifest and external Web assembly safety contracts."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[2]
def module(name):
    spec=importlib.util.spec_from_file_location(name, ROOT/'selfhost/deploy'/f'{name}.py')
    mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod);return mod
pkg=module('preview_package');web=module('preview_original_web')

class ConvergenceContracts(unittest.TestCase):
    def test_new_runtime_and_old_compatibility(self):
        old={'version':'0.1.0-preview.3','runtime':{}}
        self.assertEqual(pkg._required_files(old),pkg.REQUIRED_FILES)
        new={'version':'0.1.0-preview.4','runtime':{}}
        self.assertEqual(pkg._required_files(new),pkg.V2_REQUIRED_FILES)
        self.assertEqual(pkg._required_files({"version":"0.1.0-preview.5","runtime":{"requiredFilesVersion":3}}),pkg.V3_REQUIRED_FILES)
        self.assertEqual(pkg._required_files({"version":"0.1.0-preview.6","runtime":{"requiredFilesVersion":4}}),pkg.V4_REQUIRED_FILES)
        for number, contract, files in ((7, 5, pkg.V5_REQUIRED_FILES), (8, 6, pkg.V6_REQUIRED_FILES), (9, 7, pkg.CURRENT_REQUIRED_FILES)):
            manifest = {"version": f"0.1.0-preview.{number}"}
            self.assertEqual(pkg._required_files(manifest), files)
            manifest["runtime"] = {"requiredFilesVersion": contract}
            self.assertEqual(pkg._required_files(manifest), files)
        self.assertEqual(set(pkg.V6_ADDITIONS), {
            "apps/web/selfhost-runtime-control.js", "apps/host/src/server.mjs",
            "selfhost/deploy/usage-price.html", "selfhost/deploy/usage-price-page.mjs",
            "selfhost/device/file-web.mjs", "selfhost/device/file-browser.html", "selfhost/device/file-host.html",
        })
        self.assertTrue(set(pkg.V6_ADDITIONS).isdisjoint(pkg.V5_REQUIRED_FILES))
        self.assertEqual(set(pkg.V7_ADDITIONS), set(web.ADAPTER_FILES) - set(web.V6_ADAPTER_FILES)
                         | {"selfhost/deploy/original-web.py", "selfhost/deploy/local-provider.mjs"})
        self.assertTrue(set(pkg.V7_ADDITIONS).isdisjoint(pkg.V6_REQUIRED_FILES))
        with self.assertRaises(pkg.PackageError):
            pkg._required_files({"runtime": {"requiredFilesVersion": 8}})
        self.assertEqual(pkg._required_files({'version':'0.1.0-preview.2','runtime':{'requiredFilesVersion':2}}),pkg.V2_REQUIRED_FILES)
        self.assertTrue(set(web.ADAPTER_FILES)<=set(pkg.CURRENT_REQUIRED_FILES))
        for name in pkg.CONVERGENCE_REQUIRED_FILES + pkg.DRAIN_REQUIRED_FILES + pkg.CLOSE_REQUIRED_FILES + pkg.MODEL_UI_REQUIRED_FILES + pkg.V6_ADDITIONS + pkg.V7_ADDITIONS + pkg.BILLING_UI_REQUIRED_FILES:
            self.assertTrue((ROOT/name).is_file(),name)
            self.assertTrue(pkg._allowed_source(name),name)
    def test_v7_checks_full_adapter_set_without_changing_v4_to_v6(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            assets = root / 'assets'
            for relative in web.ADAPTER_FILES:
                for prefix in (assets, root / 'current'):
                    path = prefix / relative
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(relative)
            def check(version):
                web._check_adapter_versions(root, assets, {'runtime': {'requiredFilesVersion': version}})
            renderer = assets / "apps/desktop/.vite/renderer/main_window"
            chunks = renderer / "assets"
            chunks.mkdir(parents=True)
            (renderer / "index.html").write_text('<script type="module" src="/assets/entry.js"></script>')
            (chunks / "entry.js").write_text('import "./plans.js"')
            (chunks / "plans.js").write_text('"bot-group-plan";"data-plan-id"')
            (chunks / "files.js").write_text('"device-task-files";"/selfhost-web/device-files?task="')
            check(5)
            with self.assertRaisesRegex(web.AssemblyError, "renderer"):
                check(6)  # New component exists on disk but is not imported.
            (chunks / "entry.js").write_text('import "./plans.js";import("./files.js")')
            check(6)
            check(7)
            with self.assertRaises(web.AssemblyError):
                check(8)
            for relative in web.ADAPTER_FILES:
                path = assets / relative
                path.write_text('wrong')
                with self.assertRaises(web.AssemblyError):
                    check(7)
                if relative in web.V6_ADAPTER_FILES:
                    with self.assertRaises(web.AssemblyError):
                        check(6)
                else:
                    check(6)
                if relative in web.V5_ADAPTER_FILES:
                    with self.assertRaises(web.AssemblyError):
                        check(5)
                else:
                    check(5)
                if relative not in web.V4_ADAPTER_FILES:
                    check(4)
                path.write_text(relative)
            (assets / 'apps/host/src/profile-settings.mjs').unlink()
            with self.assertRaises(web.AssemblyError):
                check(5)
            with self.assertRaises(web.AssemblyError):
                check(6)

    def test_local_start_forwards_catalog_only_to_verified_assembly(self):
        from unittest.mock import patch
        with patch.object(web, 'verify_assembly', return_value={'assembly': '/verified'}), \
                patch.object(web, '_run_launcher', return_value={'ok': True}) as launch:
            web.main(['start', '--root', '/installed', '--profile', '/profile',
                      '--local-mode', '--local-model-catalog', 'catalog.json'])
            self.assertEqual(launch.call_args.args[1:], (Path('/verified'), 'start', '/profile',
                                                         '--local-mode', '--local-model-catalog', 'catalog.json'))

    def test_assembly_rejects_unlisted_and_changed_adapters(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp);assets=base/'assets';root=base/'root';current=root/'current';current.mkdir(parents=True)
            (current/'manifest.json').write_text(json.dumps({'version':'0.1.0-preview.6','runtime':{'requiredFilesVersion':4}}))
            for name in web.REQUIRED:
                target=assets/name
                if name.endswith('/assets'):
                    target.mkdir(parents=True);(target/'entry.js').write_text('fixture')
                else:
                    target.parent.mkdir(parents=True,exist_ok=True);target.write_text('fixture '+name)
                if name in web.ADAPTER_FILES:
                    target2=current/name;target2.parent.mkdir(parents=True,exist_ok=True);target2.write_bytes(target.read_bytes())
            result=web.assemble(root,assets);self.assertTrue(result['ok']);self.assertTrue(web.verify_assembly(root)['ok'])
            manifest=root/web.MANIFEST;original=manifest.read_bytes();doc=json.loads(original);doc['files'].pop(web.ADAPTER_FILES[0]);manifest.write_text(json.dumps(doc))
            with self.assertRaises(web.AssemblyError):web.verify_assembly(root)
            manifest.write_bytes(original);target=assets/web.ADAPTER_FILES[0];saved=target.read_bytes();target.write_text('changed')
            with self.assertRaises(web.AssemblyError):web.verify_assembly(root)
            target.write_bytes(saved);self.assertTrue(web.verify_assembly(root)['ok'])
            link=root/web.ASSEMBLY/'apps';link.unlink();link.symlink_to(base/'wrong')
            with self.assertRaises(web.AssemblyError):web.verify_assembly(root)

if __name__=='__main__':unittest.main(verbosity=2)
