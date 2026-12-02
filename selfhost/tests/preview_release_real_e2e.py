"""Reference-only acceptance for the multi-partner real preview.

The operator model gateway is never copied. These tests use synthetic
environment values and assert that no file, JSON output, command line or log
contains them. Actual gateway E2E is intentionally not run here: the runner/
models reference-only (``model_env = "inherit"``) support is being merged in
their own scopes.

Run with the backend virtualenv:

    TMPDIR=/data3/.../tmp \
    CINDY_PREVIEW_PYTHON=/data3/.../venv/bin/python \
    python selfhost/tests/preview_release_real_e2e.py -v

No real credential is read or printed.
"""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = ROOT / "selfhost" / "deploy" / "preview-release.py"
PYTHON = os.environ.get("CINDY_PREVIEW_PYTHON") or sys.executable
CLAUDE = os.environ.get("CINDY_PREVIEW_CLAUDE") or "/media/data3/dengkw/ai-stack/bin/claude"
MODEL = "tencent-cloud/deepseek-v4.1-flash-1017[1m]"
SYNTH_BASE = "http://127.0.0.1:9"
SYNTH_TOKEN = "preview-fixture-secret-do-not-use"


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def mode(path):
    return path.stat().st_mode & 0o777


def without_model_env(env):
    return {key: value for key, value in env.items()
            if key not in ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY")}


def synthetic_env():
    return {
        "ANTHROPIC_BASE_URL": SYNTH_BASE,
        "ANTHROPIC_AUTH_TOKEN": SYNTH_TOKEN,
    }


class ReferencePreviewTest(unittest.TestCase):
    events = []

    def setUp(self):
        if not Path(CLAUDE).is_file():
            self.skipTest("native Claude Code is unavailable")
        parent = os.environ.get("CINDY_PREVIEW_REAL_TMP") or tempfile.gettempdir()
        self.folder = tempfile.TemporaryDirectory(prefix="cindy-preview-ref-", dir=parent)
        self.addCleanup(self.folder.cleanup)
        self.home = Path(self.folder.name) / "profile"
        self.port = free_port()
        self.ui_port = free_port()
        while self.ui_port == self.port:
            self.ui_port = free_port()
        self.env = without_model_env({**os.environ, "CINDY_PREVIEW_PYTHON": PYTHON})
        self.started = False

    def tearDown(self):
        if self.started:
            self.run_preview("stop", expect=0)

    def run_preview(self, command, *arguments, expect=0, env=None):
        process = subprocess.run(
            [PYTHON, str(LAUNCHER), command, *arguments,
             "--data-dir", str(self.home), "--json"],
            capture_output=True, text=True, timeout=180, env={**self.env, **(env or {})},
        )
        self.assertEqual(process.returncode, expect,
                         f"{command} exit {process.returncode}\n{process.stdout}\n{process.stderr}")
        try:
            return json.loads(process.stdout)
        except ValueError:
            self.fail(f"{command} did not return JSON:\n{process.stdout}\n{process.stderr}")

    def init_two_partners(self):
        result = self.run_preview(
            "init", "--name", "Reference acceptance",
            "--port", str(self.port), "--ui-port", str(self.ui_port),
            "--real", "--claude", CLAUDE,
            "--partner", "Engineer A", "--partner", "Reviewer B",
        )
        self.assertTrue(result["ok"], result)
        return result

    def ui_opener(self):
        import http.cookiejar
        jar = http.cookiejar.CookieJar()
        return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

    def ui_call(self, opener, base, method, path, body=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"}
        if method == "POST":
            headers["Origin"] = base
        request = urllib.request.Request(base + path, data=data, headers=headers, method=method)
        try:
            with opener.open(request, timeout=20) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read().decode("utf-8"))

    def login(self):
        config = json.loads((self.home / "config.json").read_text(encoding="utf-8"))
        base = f"http://127.0.0.1:{config['uiPort']}"
        code = (self.home / "ui-code").read_text(encoding="utf-8").strip()
        opener = self.ui_opener()
        status, body = self.ui_call(opener, base, "POST", "/api/login", {"code": code})
        self.assertEqual(status, 200, body)
        return opener, base

    def assert_no_synthetic_secret_in_profile(self):
        for path in self.home.rglob("*"):
            if not path.is_file():
                continue
            try:
                data = path.read_bytes()
            except OSError:
                continue
            self.assertNotIn(SYNTH_TOKEN.encode(), data, f"synthetic token leaked into {path}")
            self.assertNotIn(SYNTH_BASE.encode(), data, f"synthetic URL leaked into {path}")
            self.assertNotIn(b"ANTHROPIC_AUTH_TOKEN", data, f"credential key leaked into {path}")
            self.assertNotIn(b"ANTHROPIC_API_KEY", data, f"credential key leaked into {path}")
            self.assertNotIn(b"ANTHROPIC_BASE_URL", data, f"gateway key leaked into {path}")

    def assert_no_synthetic_secret_in_json(self, value):
        text = json.dumps(value, ensure_ascii=False)
        self.assertNotIn(SYNTH_TOKEN, text)
        self.assertNotIn(SYNTH_BASE, text)

    def test_reference_config_fail_closed_and_multi_partner_ui(self):
        created = self.init_two_partners()
        real = created["real"]
        self.assertEqual(real["modelEnv"], "inherit")
        self.assertEqual(len(real["partners"]), 2)
        self.assertEqual([partner["partnerName"] for partner in real["partners"]],
                         ["Engineer A", "Reviewer B"])
        self.assertEqual(len(real["checks"]), 2)
        settings = json.loads((self.home / "runner" / "model-settings.json").read_text())
        self.assertEqual(settings["model"], MODEL)
        self.assertEqual(settings["model_env"], "inherit")
        self.assertEqual(settings["env"], {})
        for partner_index in (1, 2):
            config = json.loads((self.home / "runner" / "partners" / f"partner-{partner_index}"
                                 / "runner.json").read_text())
            self.assertIs(config["model_env"], True)
            self.assertNotIn("ANTHROPIC", json.dumps(config))
            self.assertNotIn("settings_file", config)
        self.assertTrue(all(item["status"] == "configured" and
                            item["modelEnvironmentResolved"] is False
                            for item in real["checks"]))
        self.assertFalse(created["real"]["modelEnvStatus"]["baseUrlPresent"])
        self.assert_no_synthetic_secret_in_json(created)

        # Missing inherited environment must fail before any process starts.
        started = self.run_preview("start", expect=2)
        self.assertIn("ANTHROPIC_BASE_URL", started["error"])
        self.assertFalse((self.home / "run.json").exists())
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", self.port), timeout=0.5).close()
        partial = self.run_preview("start", expect=2,
                                   env={"ANTHROPIC_BASE_URL": SYNTH_BASE})
        self.assertIn("ANTHROPIC_AUTH_TOKEN", partial["error"])
        self.assertFalse((self.home / "run.json").exists())

        # No-runner mode exercises UI/project/group/dispatch without a model call.
        started = self.run_preview("start", "--no-runner")
        self.started = True
        self.assertTrue(started["ok"], started)
        self.assertEqual(started["real"]["runnerMode"], "disabled")
        self.assertTrue(all(not item["running"] for item in started["real"]["runners"]))
        opener, base = self.login()
        status, session = self.ui_call(opener, base, "GET", "/api/session")
        self.assertEqual(status, 200)
        self.assertEqual(session["mode"], "real")
        self.assertEqual(len(session["real"]["partners"]), 2)
        status, partners = self.ui_call(opener, base, "GET", "/api/preview/partners")
        self.assertEqual(status, 200)
        self.assertEqual([partner["name"] for partner in partners["partners"]],
                         ["Engineer A", "Reviewer B"])
        status, added = self.ui_call(opener, base, "POST", "/api/preview/partners",
                                     {"name": "Designer C"})
        self.assertEqual(status, 200, added)
        self.assertTrue(added["restartRequired"])
        self.assertEqual(added["partner"]["partnerName"], "Designer C")
        status, partners = self.ui_call(opener, base, "GET", "/api/preview/partners")
        self.assertEqual(status, 200)
        self.assertEqual([partner["name"] for partner in partners["partners"]],
                         ["Engineer A", "Reviewer B", "Designer C"])
        config_after_add = json.loads((self.home / "config.json").read_text())
        self.assertEqual(len(config_after_add["real"]["partners"]), 3)
        partner_ids = [partner["id"] for partner in partners["partners"]]
        status, group = self.ui_call(opener, base, "POST", "/api/preview/groups", {
            "name": "Multi real group", "participants": partner_ids,
        })
        self.assertEqual(status, 200, group)
        room = group["roomId"]
        status, view = self.ui_call(opener, base, "POST", "/api/rpc",
                                    {"action": "group", "args": [room]})
        self.assertEqual(status, 200, view)
        member_ids = {member["actorId"] for member in view["group"]["members"]}
        self.assertTrue(set(partner_ids) <= member_ids, view["group"]["members"])
        status, sent = self.ui_call(opener, base, "POST", "/api/rpc", {
            "action": "send",
            "args": [{
                "groupId": room,
                "text": "Reply with text exactly MULTI_ONE and use an empty mentions array.",
                "clientId": str(uuid.uuid4()),
                "mentions": {"botIds": partner_ids},
            }],
        })
        self.assertEqual(status, 200, sent)
        self.assertEqual(len(sent["dispatches"]), 3, sent)
        status, tasks = self.ui_call(opener, base, "GET",
                                     f"/api/preview/tasks?room={room}")
        self.assertEqual(status, 200)
        self.assertEqual({task["bot_id"] for task in tasks["executions"]},
                         set(partner_ids))
        self.assertTrue(all(task["status"] == "queued" for task in tasks["executions"]))
        # A group with a subset defaults an unmentioned dispatch to its own members.
        status, subset_group = self.ui_call(opener, base, "POST", "/api/preview/groups", {
            "name": "Subset group", "participants": [partner_ids[0]],
        })
        self.assertEqual(status, 200, subset_group)
        status, subset_sent = self.ui_call(opener, base, "POST", "/api/rpc", {
            "action": "send",
            "args": [{
                "groupId": subset_group["roomId"],
                "text": "Reply with text exactly SUBSET_ONE and use an empty mentions array.",
                "clientId": str(uuid.uuid4()),
                "mentions": {"botIds": []},
            }],
        })
        self.assertEqual(status, 200, subset_sent)
        self.assertEqual([item["partnerId"] for item in subset_sent["dispatches"]],
                         [partner_ids[0]])
        stopped = self.run_preview("stop")
        self.started = False
        self.assertTrue(stopped["stopped"], stopped)
        self.assertTrue(stopped["uiStopped"], stopped)
        for port in (self.port, self.ui_port):
            with self.assertRaises(OSError):
                socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
        self.events.append({
            "name": "reference",
            "result": "PASS",
            "partners": ["Engineer A", "Reviewer B", "Designer C"],
            "partnerAddedFromUI": True,
            "failClosedWithoutEnv": True,
            "multiPartnerGroup": True,
            "multiPartnerDispatch": 3,
            "subsetDefaultDispatch": 1,
            "manualExecutionUsed": False,
        })

    def test_synthetic_env_is_inherited_and_never_serialized(self):
        created = self.init_two_partners()
        self.assert_no_synthetic_secret_in_json(created)
        started = self.run_preview("start", env=synthetic_env())
        self.started = True
        self.assertTrue(started["ok"], started)
        self.assert_no_synthetic_secret_in_json(started)
        self.assertEqual(started["real"]["runnerMode"], "enabled")
        self.assertEqual(len(started["real"]["runners"]), 2)
        runner_pids = [runner["pid"] for runner in started["real"]["runners"]]
        self.assertTrue(all(runner["running"] for runner in started["real"]["runners"]))
        for pid in runner_pids:
            environ = Path(f"/proc/{pid}/environ").read_bytes().decode("utf-8", "replace")
            cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().decode("utf-8", "replace")
            self.assertIn("ANTHROPIC_BASE_URL=" + SYNTH_BASE, environ)
            self.assertIn("ANTHROPIC_AUTH_TOKEN=" + SYNTH_TOKEN, environ)
            self.assertNotIn(SYNTH_TOKEN, cmdline)
            self.assertNotIn(SYNTH_BASE, cmdline)
        self.assert_no_synthetic_secret_in_profile()
        status = self.run_preview("status")
        self.assertTrue(status["ok"], status)
        self.assertEqual(len(status["real"]["runners"]), 2)
        self.assertTrue(all(item["running"] for item in status["real"]["runners"]))

        restarted = self.run_preview("restart", env=synthetic_env())
        self.assertTrue(restarted["ok"], restarted)
        self.assertEqual(len(restarted["real"]["runners"]), 2)
        self.assertTrue(all(item["running"] for item in restarted["real"]["runners"]))
        for pid in runner_pids:
            self.assertFalse(Path(f"/proc/{pid}").exists(), pid)
        self.assert_no_synthetic_secret_in_profile()
        stopped = self.run_preview("stop")
        self.started = False
        self.assertTrue(stopped["runnerStopped"], stopped)
        self.assertEqual(sorted(stopped["stoppedRunners"]), [1, 2])
        for runner in restarted["real"]["runners"]:
            self.assertFalse(Path(f"/proc/{runner['pid']}").exists())
        self.events.append({
            "name": "synthetic",
            "result": "PASS",
            "runners": 2,
            "envInherited": True,
            "secretSerialized": False,
            "restartLifecycle": True,
        })

    def test_ui_added_partner_starts_on_restart(self):
        created = self.init_two_partners()
        self.assertEqual(len(created["real"]["partners"]), 2)
        self.run_preview("start", "--no-runner")
        self.started = True
        opener, base = self.login()
        status, added = self.ui_call(opener, base, "POST", "/api/preview/partners",
                                     {"name": "Designer C"})
        self.assertEqual(status, 200, added)
        self.assertTrue(added["restartRequired"])
        stopped = self.run_preview("stop")
        self.started = False
        self.assertTrue(stopped["stopped"], stopped)
        started = self.run_preview("start", env=synthetic_env())
        self.started = True
        self.assertTrue(started["ok"], started)
        self.assertEqual(len(started["real"]["partners"]), 3)
        self.assertEqual(len(started["real"]["runners"]), 3)
        self.assertTrue(all(item["running"] for item in started["real"]["runners"]))
        self.assertEqual(sorted(item["index"] for item in started["real"]["runners"]),
                         [1, 2, 3])
        self.assert_no_synthetic_secret_in_profile()
        stopped = self.run_preview("stop")
        self.started = False
        self.assertEqual(sorted(stopped["stoppedRunners"]), [1, 2, 3])
        self.events.append({
            "name": "ui-add-partner",
            "result": "PASS",
            "addedFromUI": True,
            "runnersAfterRestart": 3,
        })

    @classmethod
    def tearDownClass(cls):
        target = os.environ.get("CINDY_PREVIEW_REFERENCE_EVIDENCE")
        if target and cls.events:
            path = Path(target)
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            path.write_text(json.dumps(cls.events, ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8")


if __name__ == "__main__":
    unittest.main(verbosity=2)
