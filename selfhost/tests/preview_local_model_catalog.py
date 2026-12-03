"""D01 launcher unit tests. Stop before spawn; use only synthetic local files."""
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "deploy" / "original-web.py"
SPEC = importlib.util.spec_from_file_location("original_web", SCRIPT)
launcher = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(launcher)


class LocalCatalogTest(unittest.TestCase):
    def test_host_receives_only_an_explicit_catalog_reference(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp)
            for file in ("apps/desktop/.vite/renderer/main_window/index.html", "apps/host/src/main.ts",
                         "node_modules/tsx", "catalog.json"):
                path = repo / file
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("{}")
            args = ["start", "--repo", temp, "--profile", str(repo / "profile"), "--local-mode"]
            class StopBeforeSpawn(Exception):
                pass
            with patch.dict(os.environ, {"PATH": "/usr/bin", "XDT_MODELS_URL": "https://unused.invalid",
                                         "XDT_MODELS_PATH": "unrelated.json"}, clear=True), \
                    patch.object(launcher.shutil, "which", return_value="/usr/bin/node"), \
                    patch.object(launcher, "free_port", return_value=12345), \
                    patch.object(launcher, "spawn_detached", side_effect=StopBeforeSpawn) as spawn:
                for catalog in (None, str(repo / "catalog.json")):
                    with self.assertRaises(StopBeforeSpawn):
                        launcher.main(args + (["--local-model-catalog", catalog] if catalog else []))
                    env = spawn.call_args.kwargs["env"]
                    self.assertEqual(env.get("XDT_MODELS_PATH"), catalog)
                    self.assertEqual(env["CINDY_LOCAL_PROVIDER_RUNTIME_DIR"], str(SCRIPT.parent))
                    self.assertEqual(env["XDT_DISABLE_MODELS_FETCH"], "1")
                    self.assertNotIn("XDT_MODELS_URL", env)
                    self.assertNotIn("CINDY_HOST_OWNER", env)
                    self.assertNotIn("CINDY_SELFHOST_WEB_ORIGIN", env)
                self.assertEqual(spawn.call_count, 2)


if __name__ == "__main__":
    unittest.main()
