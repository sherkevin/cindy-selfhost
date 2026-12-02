"""Integrated acceptance for the isolated preview launcher.

Run it directly with the same interpreter used for the backend::

    TMPDIR=<data3 path> python selfhost/tests/preview_release_e2e.py -v

The test drives the command line, a real aiohttp listener, SQLite and the
execution queue.  It never reads or prints the bootstrap token.
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = ROOT / "selfhost" / "deploy" / "preview-release.py"
PYTHON = os.environ.get("CINDY_PREVIEW_PYTHON") or sys.executable


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def mode(path):
    return path.stat().st_mode & 0o777


class PreviewReleaseTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(prefix="cindy-preview-e2e-")
        self.addCleanup(self.folder.cleanup)
        self.home = Path(self.folder.name) / "profile"
        self.port = free_port()
        self.env = {**os.environ, "CINDY_PREVIEW_PYTHON": PYTHON}
        self.started = False

    def tearDown(self):
        if self.started:
            self.run_preview("stop", expect=0)

    def run_preview(self, command, *arguments, expect=0):
        process = subprocess.run(
            [PYTHON, str(LAUNCHER), command, *arguments,
             "--data-dir", str(self.home), "--json"],
            capture_output=True, text=True, timeout=180, env=self.env,
        )
        self.assertEqual(process.returncode, expect,
                         f"{command} exit {process.returncode}\n{process.stdout}\n{process.stderr}")
        try:
            return json.loads(process.stdout)
        except ValueError:
            self.fail(f"{command} did not return JSON:\n{process.stdout}\n{process.stderr}")

    def init(self, *arguments):
        result = self.run_preview("init", "--name", "Preview acceptance",
                                  "--port", str(self.port), *arguments)
        self.assertTrue(result["ok"])
        self.assertEqual(result["port"], self.port)
        self.assertNotIn('"token"', json.dumps(result))
        return result

    def start(self):
        result = self.run_preview("start")
        if result.get("pid"):
            self.started = True
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["healthy"] if "healthy" in result else result["authenticated"])
        return result

    def test_lifecycle_task_path_restart_and_permissions(self):
        created = self.init()
        actor = created["account"]["actorId"]
        self.assertEqual(mode(self.home), 0o700)
        self.assertEqual(mode(self.home / "account.json"), 0o600)
        self.assertEqual(mode(self.home / "config.json"), 0o600)
        config = json.loads((self.home / "config.json").read_text(encoding="utf-8"))
        self.assertNotIn("token", json.dumps(config).lower())

        started = self.start()
        pid = started["pid"]
        self.assertTrue(started["baseUrl"].startswith("http://127.0.0.1:"))
        self.assertFalse(started["webUi"]["rendererPresent"])
        self.assertFalse(started["webUi"]["launchableByThisPreview"])

        status = self.run_preview("status")
        self.assertTrue(status["ok"])
        self.assertTrue(status["healthy"])
        self.assertEqual(status["meActorId"], actor)
        self.assertEqual(status["provider"]["region"], "global")

        # The stock server hard-codes the loopback bind; verify it in /proc.
        table = Path(f"/proc/{pid}/net/tcp").read_text(encoding="ascii").splitlines()[1:]
        port = f"{self.port:04X}"
        entries = [line.split() for line in table if line.split()[1].endswith(":" + port)]
        listeners = [row for row in entries if row[3] == "0A"]
        self.assertTrue(listeners, "no TCP listener for the preview port")
        self.assertTrue(all(row[1].startswith("0100007F") for row in listeners))
        self.assertFalse(any(row[1].startswith("00000000") for row in entries))

        smoke = self.run_preview("smoke")
        self.assertTrue(smoke["ok"], smoke)
        self.assertTrue(all(smoke["checks"].values()), smoke["checks"])
        self.assertEqual(smoke["actorId"], actor)
        room = smoke["roomId"]

        logs = self.run_preview("logs", "--lines", "20")
        self.assertTrue(Path(logs["path"]).is_file())
        self.assertEqual(mode(Path(logs["path"])), 0o600)
        self.assertFalse(any("Bearer " in line for line in logs["lines"]))

        stopped = self.run_preview("stop")
        self.assertTrue(stopped["stopped"])
        self.assertFalse(stopped["portListening"])
        self.started = False
        self.assertFalse(Path(f"/proc/{pid}").exists())
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", self.port), timeout=0.5).close()

        offline = self.run_preview("status", expect=3)
        self.assertFalse(offline["ok"])
        self.assertFalse(offline["process"])

        restarted = self.start()
        self.assertNotEqual(restarted["pid"], pid)
        check = self.run_preview("smoke", "--check")
        self.assertTrue(check["ok"], check)
        self.assertTrue(check["messagesPresent"])
        self.assertEqual(check["roomId"], room)
        after = self.run_preview("status")
        self.assertTrue(after["healthy"])
        self.assertEqual(after["meActorId"], actor)

    def test_optional_capability_flags_reach_the_service(self):
        self.init("--single-speaker", "--group-assistant")
        self.start()
        status = self.run_preview("status")
        self.assertEqual(status["features"], {"singleSpeaker": True, "groupAssistant": True,
                                              "groupAssistantDevice": False})
        self.assertEqual(status["capabilities"].get("groupSingleSpeaker"), 1)
        self.assertEqual(status["capabilities"].get("groupAssistant"), 1)
        smoke = self.run_preview("smoke")
        self.assertTrue(smoke["ok"], smoke)


if __name__ == "__main__":
    unittest.main(verbosity=2)
