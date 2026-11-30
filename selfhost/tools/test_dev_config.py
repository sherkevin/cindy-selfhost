import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


TOOLS = Path(__file__).resolve().parent


class DevConfigTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.source = self.base / "source"
        self.source.mkdir()
        self.target = self.base / "config"
        fixture = {
            "schemaVersion": 1,
            "chatApiBaseUrl": "https://old.example",
            "authApiBaseUrl": "https://old.example",
            "cdnBaseUrl": "https://old.example",
            "futureOptionalUrl": "https://old.example",
            "opaqueMetadata": {"url": "https://old.example"},
        }
        for filename in ("endpoint.json", "endpoint.global.json"):
            (self.source / filename).write_text(json.dumps(fixture), encoding="utf-8")
        self.mirrors = self.source / "endpoint-manifest-mirrors.json"
        self.mirrors.write_text('{"cn":["https://old.example"],"global":[]}', encoding="utf-8")

    def invoke(self, *args):
        return subprocess.run([sys.executable, *map(str, args)], capture_output=True, text=True)

    def generate(self, chat, *args, output=None):
        return self.invoke(TOOLS / "generate_dev_config.py", self.source, output or self.target,
                           "--chat-base", chat, *args)

    def test_loopback_and_source_integrity(self):
        before = {p: p.read_bytes() for p in self.source.iterdir()}
        run = self.generate("http://[::1]:8443")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(before, {p: p.read_bytes() for p in self.source.iterdir()})
        rows = self.invoke(TOOLS / "inventory_endpoints.py", self.target, "--allow-host", "::1")
        self.assertEqual(rows.returncode, 0, rows.stderr)
        self.assertEqual(len(json.loads(rows.stdout)["destinations"]), 2)
        self.assertNotIn("old.example", "".join(p.read_text() for p in self.target.glob("*.json")))
        self.assertEqual(self.generate("http://127.0.0.1").returncode, 2)

    def test_own_https_with_separate_realms_and_mirrors(self):
        run = self.generate("https://chat.example", "--manifest-base", "https://assets.example/a",
                            "--mirror-base", "https://mirror.example/a",
                            "--cn-auth-base", "https://auth-cn.example",
                            "--global-auth-base", "https://auth-global.example")
        self.assertEqual(run.returncode, 0, run.stderr)
        mirrors = json.loads((self.target / self.mirrors.name).read_text())
        for region, filename in (("cn", "endpoint.json"), ("global", "endpoint.global.json")):
            raw = (self.target / filename).read_text()
            self.assertEqual(raw, (self.target / region / "endpoint.json").read_text())
            manifest = json.loads(raw)
            self.assertEqual(manifest["region"], region)
            self.assertEqual(manifest["authApiBaseUrl"], f"https://auth-{region}.example")
            self.assertEqual(manifest["cdnBaseUrl"], f"https://assets.example/a/{region}")
            self.assertEqual(mirrors[region], [f"https://mirror.example/a/{region}/endpoint.json"])

    def test_invalid_urls_and_output_paths(self):
        for value in ("http://chat.example", "https://user:pass@chat.example",
                      "https://chat.example/?token=secret", "https://chat.example:99999"):
            with self.subTest(value=value):
                self.assertEqual(self.generate(value).returncode, 2)
        for output in (self.source, self.source / "nested"):
            with self.subTest(output=output):
                self.assertEqual(self.generate("https://chat.example", output=output).returncode, 2)
        self.assertFalse(self.target.exists())

    def test_no_partial_output_on_invalid_source(self):
        (self.source / "endpoint.global.json").write_text('{"schemaVersion":2}')
        self.assertEqual(self.generate("https://chat.example").returncode, 2)
        self.assertFalse(self.target.exists())


if __name__ == "__main__":
    unittest.main()
