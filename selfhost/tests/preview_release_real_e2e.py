"""Synthetic-environment acceptance for the multi-partner real preview.

The operator model gateway is never copied. These tests use synthetic
environment values and assert that no file, JSON output, command line or log
contains them. The inherited model_env contract is now merged; actual gateway
regression remains a separate controller run because these tests intentionally
point the native harness at an unreachable loopback endpoint.

Run with the backend virtualenv:

    TMPDIR=/data3/.../tmp \
    CINDY_PREVIEW_PYTHON=/data3/.../venv/bin/python \
    python selfhost/tests/preview_release_real_e2e.py -v

No real credential is read or printed.
"""
import importlib.util
import json
import os
from pathlib import Path
import signal
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock
import urllib.error
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = ROOT / "selfhost" / "deploy" / "preview-release.py"
ADD_PARTNER = ROOT / "selfhost" / "deploy" / "preview_add_partner.py"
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


def load_launcher_module():
    spec = importlib.util.spec_from_file_location("preview_release_hot_add", LAUNCHER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_add_module():
    spec = importlib.util.spec_from_file_location("preview_add_partner_under_test", ADD_PARTNER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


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
        self.assertTrue(started["hotAdd"]["enabled"], started["hotAdd"])
        self.assertTrue(started["hotAdd"]["running"], started["hotAdd"])
        self.assertEqual(len(started["real"]["runners"]), 2)
        runner_pids = [runner["pid"] for runner in started["real"]["runners"]]
        self.assertTrue(all(runner["running"] for runner in started["real"]["runners"]))
        node_environ = Path(f"/proc/{started['ui']['pid']}/environ").read_bytes().decode(
            "utf-8", "replace")
        self.assertNotIn("ANTHROPIC_BASE_URL=", node_environ)
        self.assertNotIn("ANTHROPIC_AUTH_TOKEN=", node_environ)
        hot_environ = Path(f"/proc/{started['hotAdd']['pid']}/environ").read_bytes().decode(
            "utf-8", "replace")
        self.assertIn("ANTHROPIC_BASE_URL=" + SYNTH_BASE, hot_environ)
        self.assertIn("ANTHROPIC_AUTH_TOKEN=" + SYNTH_TOKEN, hot_environ)
        hot_socket = self.home / "runner" / "hot-add.sock"
        socket_stat = hot_socket.lstat()
        self.assertTrue(stat.S_ISSOCK(socket_stat.st_mode))
        self.assertEqual(socket_stat.st_mode & 0o777, 0o600)
        self.assertEqual(socket_stat.st_uid, os.getuid())
        self.assertEqual((self.home / "runner").stat().st_mode & 0o777, 0o700)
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
        self.assertTrue(stopped["hotAddStopped"], stopped)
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

    def test_live_add_keeps_existing_runners_and_starts_new(self):
        created = self.init_two_partners()
        started = self.run_preview("start", env=synthetic_env())
        self.started = True
        self.assertTrue(started["ok"], started)
        existing = {item["index"]: item for item in started["real"]["runners"]}
        existing_pids = {index: item["pid"] for index, item in existing.items()}
        self.assertTrue(all(item["running"] for item in existing.values()))

        opener, base = self.login()
        status, added = self.ui_call(opener, base, "POST", "/api/preview/partners",
                                     {"name": "Designer C"})
        self.assertEqual(status, 200, added)
        self.assertTrue(added["runnerStarted"], added)
        self.assertFalse(added["restartRequired"], added)
        new_partner_id = added["partner"]["partnerId"]
        new_index = added["partner"]["index"]
        account = json.loads((self.home / "account.json").read_text())
        connection = sqlite3.connect(self.home / "data" / "preview.sqlite")
        try:
            owner = connection.execute("SELECT owner FROM actors WHERE id=?",
                                       (new_partner_id,)).fetchone()
        finally:
            connection.close()
        self.assertEqual(owner[0], account["actorId"],
                         "new partner must belong to the preview account")

        record = json.loads((self.home / "run.json").read_text())
        runners = {item["index"]: item for item in record["runners"]}
        self.assertEqual(sorted(runners), [1, 2, new_index])
        for index, pid in existing_pids.items():
            self.assertEqual(runners[index]["pid"], pid)
            self.assertTrue(Path(f"/proc/{pid}").exists(), f"existing runner {index} died")
        self.assertNotIn(runners[new_index]["pid"], existing_pids.values())
        status, repeated = self.ui_call(opener, base, "POST", "/api/preview/partners",
                                        {"name": "Designer C"})
        self.assertEqual(status, 200, repeated)
        self.assertTrue(repeated["existing"])
        self.assertTrue(repeated["runnerStarted"])
        self.assertEqual(repeated["partner"]["partnerId"], new_partner_id)
        self.assertEqual(len(json.loads((self.home / "run.json").read_text())["runners"]), 3)
        self.assert_no_synthetic_secret_in_profile()

        # The new runner must not remain idle: dispatch one real project task and
        # observe it leave the queue. With the synthetic unreachable loopback
        # endpoint it will fail at the model call, which still proves claim.
        status, partners = self.ui_call(opener, base, "GET", "/api/preview/partners")
        self.assertEqual(status, 200)
        status, group = self.ui_call(opener, base, "POST", "/api/preview/groups", {
            "name": "Live add group", "participants": [new_partner_id],
        })
        self.assertEqual(status, 200, group)
        room = group["roomId"]
        status, sent = self.ui_call(opener, base, "POST", "/api/rpc", {
            "action": "send",
            "args": [{
                "groupId": room,
                "text": "Reply with text exactly LIVE_ADD_ONE and use an empty mentions array.",
                "clientId": str(uuid.uuid4()),
                "mentions": {"botIds": [new_partner_id]},
            }],
        })
        self.assertEqual(status, 200, sent)
        deadline = time.monotonic() + 90
        observed = None
        while time.monotonic() < deadline:
            status, tasks = self.ui_call(opener, base, "GET",
                                         f"/api/preview/tasks?room={room}")
            self.assertEqual(status, 200)
            execution = next((item for item in tasks["executions"]
                              if item["bot_id"] == new_partner_id), None)
            if execution and execution["status"] != "queued":
                observed = execution["status"]
                break
            time.sleep(1.0)
        self.assertIn(observed, ("running", "failed", "completed"),
                      f"new runner did not claim its task: {observed}")
        for index, pid in existing_pids.items():
            self.assertTrue(Path(f"/proc/{pid}").exists(), f"existing runner {index} died")

        # Concurrent CLI additions are serialized and do not disturb old runners.
        concurrent_env = {**self.env, **synthetic_env()}
        processes = [subprocess.Popen(
            [PYTHON, str(LAUNCHER), "add-partner", "--name", name,
             "--data-dir", str(self.home), "--json"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=concurrent_env)
            for name in ("Concurrent X", "Concurrent Y")]
        results = []
        for process in processes:
            stdout, stderr = process.communicate(timeout=120)
            self.assertEqual(process.returncode, 0, stderr)
            results.append(json.loads(stdout))
        self.assertTrue(all(result["runnerStarted"] for result in results), results)
        record = json.loads((self.home / "run.json").read_text())
        self.assertEqual(len(record["runners"]), 5)
        for index, pid in existing_pids.items():
            self.assertTrue(Path(f"/proc/{pid}").exists(), f"existing runner {index} died")
        self.assert_no_synthetic_secret_in_profile()

        # A failed live start must roll back only the attempted partner.
        before = json.loads((self.home / "config.json").read_text())["real"]["partners"]
        connection = sqlite3.connect(self.home / "data" / "preview.sqlite")
        try:
            before_actors = connection.execute(
                "SELECT count(*) FROM actors WHERE external LIKE 'preview-real-partner-ui-%'"
            ).fetchone()[0]
        finally:
            connection.close()
        failed = self.run_preview("add-partner", "--name", "Rollback Probe", expect=2)
        self.assertIn("添加伙伴失败", failed["error"])
        after = json.loads((self.home / "config.json").read_text())["real"]["partners"]
        self.assertEqual(after, before)
        self.assertEqual(len(json.loads((self.home / "run.json").read_text())["runners"]), 5)
        self.assertFalse((self.home / "runner" / "partners" / "partner-6.token").exists())
        self.assertFalse((self.home / "runner" / "partners" / "partner-6").exists())
        connection = sqlite3.connect(self.home / "data" / "preview.sqlite")
        try:
            after_actors = connection.execute(
                "SELECT count(*) FROM actors WHERE external LIKE 'preview-real-partner-ui-%'"
            ).fetchone()[0]
            probe_actor = connection.execute(
                "SELECT 1 FROM actors WHERE name='Rollback Probe'").fetchone()
        finally:
            connection.close()
        self.assertEqual(after_actors, before_actors,
                         "failed add left a new partner actor")
        self.assertIsNone(probe_actor, "failed add left an actor named Rollback Probe")
        for index, pid in existing_pids.items():
            self.assertTrue(Path(f"/proc/{pid}").exists(), f"existing runner {index} died")

        stopped = self.run_preview("stop")
        self.started = False
        self.assertEqual(sorted(stopped["stoppedRunners"]), [1, 2, 3, 4, 5])
        for runner in record["runners"]:
            self.assertFalse(Path(f"/proc/{runner['pid']}").exists())
        self.events.append({
            "name": "live-add-partner",
            "result": "PASS",
            "existingRunnersPreserved": True,
            "newRunnerStarted": True,
            "newRunnerClaimedTask": observed,
            "concurrentAdds": 2,
            "rollbackIsolated": True,
            "accountIsolated": True,
            "runnersAfterAdds": 5,
        })

    def test_lifecycle_lock_serializes_add_with_stop(self):
        import fcntl
        self.init_two_partners()
        started = self.run_preview("start", env=synthetic_env())
        self.started = True
        self.assertTrue(started["ok"], started)
        initial_pids = [item["pid"] for item in started["real"]["runners"]]
        descriptor = os.open(self.home / "lifecycle.lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            add_env = {**self.env, **synthetic_env()}
            adding = subprocess.Popen(
                [PYTHON, str(LAUNCHER), "add-partner", "--name", "Locked Add",
                 "--data-dir", str(self.home), "--json"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=add_env)
            stopping = subprocess.Popen(
                [PYTHON, str(LAUNCHER), "stop", "--data-dir", str(self.home), "--json"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=self.env)
            time.sleep(1.0)
            self.assertIsNone(adding.poll(), "add ignored the lifecycle lock")
            self.assertIsNone(stopping.poll(), "stop ignored the lifecycle lock")
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
            os.close(descriptor)
        add_out, add_err = adding.communicate(timeout=120)
        stop_out, stop_err = stopping.communicate(timeout=120)
        self.assertEqual(adding.returncode, 0, add_err)
        self.assertEqual(stopping.returncode, 0, stop_err)
        self.assertFalse((self.home / "run.json").exists(),
                         "lifecycle race resurrected the process registry")
        for pid in initial_pids:
            self.assertFalse(Path(f"/proc/{pid}").exists(), pid)
        self.started = False
        self.events.append({
            "name": "lifecycle-lock",
            "result": "PASS",
            "addSerializedWithStop": True,
            "registryResurrected": False,
        })

    def test_unsupported_lock_fails_closed(self):
        launcher = load_launcher_module()
        old_fcntl, old_msvcrt = launcher.fcntl, launcher.msvcrt
        launcher.fcntl = None
        launcher.msvcrt = None
        try:
            with self.assertRaises(launcher.PreviewError) as raised:
                with launcher.lifecycle_lock(self.home):
                    pass
            self.assertIn("文件锁", str(raised.exception))
        finally:
            launcher.fcntl = old_fcntl
            launcher.msvcrt = old_msvcrt
        self.events.append({
            "name": "unsupported-lock",
            "result": "PASS",
            "failClosed": True,
        })

    def test_rollback_never_stops_a_reused_runner(self):
        from unittest import mock
        launcher = load_launcher_module()
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        partner_id = str(uuid.uuid4())
        config = {
            "real": {"enabled": True, "partners": [{
                "index": 1, "partnerId": partner_id, "partnerName": "Existing",
            }]},
            "python": PYTHON,
        }
        record = {"runnerMode": "enabled", "pid": 111,
                  "runners": [{"index": 1, "pid": 99999, "partnerName": "Existing"}]}
        stopped = []
        started = []
        args = types.SimpleNamespace(data_dir=str(self.home), name="Existing",
                                     python=PYTHON, json=True)
        with mock.patch.multiple(
                launcher,
                load_config=lambda home: config,
                record_state=lambda home: (record, "verified"),
                run_add_script=lambda home, python, name=None, remove_partner_id=None: {
                    "existing": True, "partnerId": partner_id},
                sync_ui_state=lambda home, real: None,
                inherited_model_env=lambda: {},
                runner_process_state=lambda pid, home, index: "verified",
                start_runner=lambda *a, **k: started.append(1) or {},
                stop_process=lambda pid, timeout: stopped.append(pid) or True,
                write_json=lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")),
        ):
            with self.assertRaises(launcher.PreviewError):
                launcher.command_add_partner(args)
        self.assertEqual(started, [])
        self.assertEqual(stopped, [], "rollback stopped a runner it did not spawn")
        self.events.append({
            "name": "rollback-reused-runner",
            "result": "PASS",
            "reusedRunnerStopped": False,
        })

    def test_explicit_cold_add_skips_run_state_and_lifecycle(self):
        self.init_two_partners()
        dummy = subprocess.Popen([PYTHON, "-c", "import time; time.sleep(60)"])
        self.addCleanup(lambda: (dummy.kill(), dummy.wait()) if dummy.poll() is None else None)
        lifecycle = self.home / "lifecycle.lock"
        self.assertFalse(lifecycle.exists())
        run_file = self.home / "run.json"
        run_file.write_text(json.dumps({
            "schemaVersion": 1, "pid": dummy.pid, "port": self.port,
            "baseUrl": f"http://127.0.0.1:{self.port}",
            "runnerMode": "enabled",
            "runners": [{"index": 1, "pid": dummy.pid}],
        }) + "\n", encoding="utf-8")
        before = run_file.read_text()
        result = self.run_preview("add-partner", "--name", "Cold Bypass", "--no-runner")
        self.assertTrue(result["ok"], result)
        self.assertFalse(result["runnerStarted"])
        self.assertTrue(result["restartRequired"])
        self.assertEqual(run_file.read_text(), before,
                         "explicit cold add touched the lifecycle registry")
        self.assertFalse(lifecycle.exists(),
                         "explicit cold add touched lifecycle.lock")
        config = json.loads((self.home / "config.json").read_text())
        self.assertEqual(len(config["real"]["partners"]), 3)
        self.assertIsNone(dummy.poll(), "explicit cold add signalled the stale pid")
        self.events.append({
            "name": "explicit-cold-add",
            "result": "PASS",
            "runStateTouched": False,
            "processProbed": False,
            "restartRequired": True,
        })

    def test_hot_add_identity_includes_profile_and_socket(self):
        launcher = load_launcher_module()
        other = self.home.parent / "other-preview-profile"
        other.mkdir(mode=0o700, parents=True, exist_ok=True)
        dummy = subprocess.Popen([
            PYTHON, "-c", "import time; time.sleep(60)",
            str(ROOT / "selfhost" / "deploy" / "preview_hot_add.py"),
            "--home", str(other), "--socket", "runner/hot-add.sock",
        ])
        self.addCleanup(lambda: (dummy.kill(), dummy.wait()) if dummy.poll() is None else None)
        self.assertEqual(launcher.hot_add_process_state(dummy.pid, self.home),
                         "unverified")
        self.assertEqual(launcher.hot_add_process_state(dummy.pid, other),
                         "verified")
        record = {"hotAdd": {"enabled": True, "pid": dummy.pid,
                             "socket": "runner/hot-add.sock"}}
        status = launcher.hot_add_status(record, self.home)
        self.assertFalse(status["running"])
        self.assertEqual(status["state"], "unverified")
        self.events.append({
            "name": "hot-add-identity",
            "result": "PASS",
            "otherProfilePidRejected": True,
        })

    def test_partial_provisioning_removes_actor_grant_and_files(self):
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("permission-failure rollback test requires a non-root user")
        self.init_two_partners()
        config_before = json.loads((self.home / "config.json").read_text())
        ui_before = json.loads((self.home / "runner" / "ui-real.json").read_text())
        connection = sqlite3.connect(self.home / "data" / "preview.sqlite")
        try:
            actors_before = connection.execute(
                "SELECT count(*) FROM actors WHERE external LIKE 'preview-real-partner-ui-%'"
            ).fetchone()[0]
            grants_before = connection.execute(
                "SELECT count(*) FROM runner_grants").fetchone()[0]
            bots_before = connection.execute(
                "SELECT count(*) FROM control_bots").fetchone()[0]
        finally:
            connection.close()
        old_mode = self.home.stat().st_mode & 0o777
        os.chmod(self.home, 0o500)
        try:
            failed = subprocess.run(
                [PYTHON, str(ROOT / "selfhost" / "deploy" / "preview_add_partner.py"),
                 "--data-dir", str(self.home), "--name", "Partial Fail"],
                capture_output=True, text=True, env=self.env, timeout=120)
        finally:
            os.chmod(self.home, old_mode)
        self.assertNotEqual(failed.returncode, 0, failed.stdout)
        self.assertEqual(json.loads((self.home / "config.json").read_text()), config_before)
        self.assertEqual(json.loads((self.home / "runner" / "ui-real.json").read_text()),
                         ui_before)
        connection = sqlite3.connect(self.home / "data" / "preview.sqlite")
        try:
            self.assertIsNone(connection.execute(
                "SELECT 1 FROM actors WHERE name='Partial Fail'").fetchone())
            self.assertEqual(connection.execute(
                "SELECT count(*) FROM actors WHERE external LIKE 'preview-real-partner-ui-%'"
            ).fetchone()[0], actors_before)
            self.assertEqual(connection.execute(
                "SELECT count(*) FROM runner_grants").fetchone()[0], grants_before)
            self.assertEqual(connection.execute(
                "SELECT count(*) FROM control_bots").fetchone()[0], bots_before)
        finally:
            connection.close()
        self.assertFalse((self.home / "runner" / "partners" / "partner-3.token").exists())
        self.assertFalse((self.home / "runner" / "partners" / "partner-3").exists())
        self.events.append({
            "name": "partial-provisioning-cleanup",
            "result": "PASS",
            "actorRemoved": True,
            "grantRemoved": True,
            "priorRecordsPreserved": True,
        })

    def test_windows_liveness_uses_win32_query_not_kill(self):
        launcher = load_launcher_module()
        with mock.patch.object(launcher, "_windows_process_alive",
                               return_value=True) as probe, \
                mock.patch.object(launcher.os, "kill",
                                  side_effect=AssertionError("os.kill must not run on Windows")):
            self.assertTrue(launcher.is_alive(4321, platform="nt"))
        probe.assert_called_once_with(4321)
        self.events.append({
            "name": "windows-liveness",
            "result": "PASS",
            "usedWin32Query": True,
            "usedOsKill": False,
        })

    def test_windows_cmdline_uses_non_mutating_powershell(self):
        launcher = load_launcher_module()
        probe = types.SimpleNamespace(returncode=0, stdout="cmdline\n", stderr="")
        with mock.patch.object(launcher.shutil, "which", return_value="/fake/pwsh"), \
                mock.patch.object(launcher.subprocess, "run", return_value=probe) as runner, \
                mock.patch.object(launcher.os, "kill",
                                  side_effect=AssertionError("os.kill must not run on Windows")):
            self.assertEqual(launcher.process_cmdline(4321, platform="nt"),
                             b"cmdline\n")
        command = runner.call_args[0][0]
        self.assertEqual(command[0], "/fake/pwsh")
        self.assertIn("4321", " ".join(command))
        self.events.append({
            "name": "windows-cmdline",
            "result": "PASS",
            "powershellProbe": True,
            "usedOsKill": False,
        })

    def test_cmdline_identity_exact_pairs_spaces_and_prefix(self):
        launcher = load_launcher_module()
        spaced = self.home.parent / "profile with spaces"
        prefixed = Path(str(spaced) + "-sibling")
        spaced.mkdir(mode=0o700, parents=True, exist_ok=True)
        prefixed.mkdir(mode=0o700, parents=True, exist_ok=True)
        dummy = subprocess.Popen([
            PYTHON, "-c", "import time; time.sleep(60)",
            str(ROOT / "selfhost" / "deploy" / "preview_hot_add.py"),
            "--home", str(prefixed), "--socket", "runner/hot-add.sock",
        ])
        self.addCleanup(lambda: (dummy.kill(), dummy.wait()) if dummy.poll() is None else None)
        # "profile with spaces" is a strict prefix of the actual home; exact
        # option/value matching must reject it.
        self.assertEqual(launcher.hot_add_process_state(dummy.pid, spaced),
                         "unverified")
        self.assertEqual(launcher.hot_add_process_state(dummy.pid, prefixed),
                         "verified")
        tokens = ["python", "preview_hot_add.py", "--home", "/tmp/a b",
                  "--socket", "runner/hot-add.sock"]
        self.assertTrue(launcher._cmdline_matches(tokens, [
            "preview_hot_add.py", ("--home", "/tmp/a b"),
            ("--socket", "runner/hot-add.sock")]))
        self.assertFalse(launcher._cmdline_matches(tokens, [
            "preview_hot_add.py", ("--home", "/tmp/a"),
            ("--socket", "runner/hot-add.sock")]))
        self.events.append({
            "name": "cmdline-identity",
            "result": "PASS",
            "spacesMatched": True,
            "samePrefixRejected": True,
        })

    def test_cmdline_identity_rejects_duplicate_options(self):
        launcher = load_launcher_module()
        duplicate_home = ["python", "preview_hot_add.py",
                          "--home", "/tmp/a", "--home", "/tmp/a",
                          "--socket", "runner/hot-add.sock"]
        self.assertFalse(launcher._cmdline_matches(duplicate_home, [
            "preview_hot_add.py", ("--home", "/tmp/a"),
            ("--socket", "runner/hot-add.sock")]))
        duplicate_socket = ["python", "preview_hot_add.py",
                            "--home", "/tmp/a",
                            "--socket", "runner/hot-add.sock",
                            "--socket", "runner/hot-add.sock"]
        self.assertFalse(launcher._cmdline_matches(duplicate_socket, [
            "preview_hot_add.py", ("--home", "/tmp/a"),
            ("--socket", "runner/hot-add.sock")]))
        self.events.append({
            "name": "cmdline-ambiguity",
            "result": "PASS",
            "duplicateOptionsRejected": True,
        })

    def test_non_linux_process_identity_fails_safe(self):
        launcher = load_launcher_module()
        with mock.patch.object(launcher.sys, "platform", "win32"), \
                mock.patch.object(launcher, "is_alive", return_value=True), \
                mock.patch.object(launcher, "process_cmdline",
                                  side_effect=AssertionError("argv probe must not run")):
            self.assertEqual(launcher.process_state(4321, [
                "preview_hot_add.py", ("--home", "/tmp/a")]), "unverified")
        self.events.append({
            "name": "non-linux-identity",
            "result": "PASS",
            "failSafe": True,
        })

    def test_rollback_preserves_second_grant_and_adopted_actor(self):
        module = load_add_module()
        db = Path(self.folder.name) / "grant-audit.sqlite"
        store = module.Store(db)
        try:
            owner = store.create_user("Grant owner")["actorId"]
            supervisor = module.Supervisor(store)
            runners = module.RunnerAPI(store)

            def make_bot(name):
                external = module.PARTNER_EXTERNAL_PREFIX + uuid.uuid4().hex
                bot = store.register_bot(owner, {
                    "kind": "bot", "name": name, "externalId": external})
                return bot["id"], external

            bot, external = make_bot("Second Grant")
            project = supervisor.create_project(owner, "Second grant project", [bot])["projectId"]
            first_grant, _ = runners.grant(project, bot, 7)
            second_grant, _ = runners.grant(project, bot, 7)
            result = module.retire_or_delete_actor(
                store, project, bot, owner, external,
                grant_id=first_grant["grantId"], link_created=True)
            self.assertEqual(result, "preserved")
            self.assertIsNone(store.db.execute(
                "SELECT 1 FROM runner_grants WHERE id=?", (first_grant["grantId"],)).fetchone())
            self.assertIsNotNone(store.db.execute(
                "SELECT 1 FROM runner_grants WHERE id=?", (second_grant["grantId"],)).fetchone())
            self.assertIsNotNone(store.db.execute(
                "SELECT 1 FROM control_bots WHERE project=? AND bot=?", (project, bot)).fetchone())
            actor = store.db.execute("SELECT * FROM actors WHERE id=?", (bot,)).fetchone()
            self.assertIsNotNone(actor)
            self.assertEqual(actor["disabled"], 0, "adopted actor was globally disabled")

            sole_bot, sole_external = make_bot("Sole Grant")
            sole_project = supervisor.create_project(owner, "Sole grant project", [sole_bot])["projectId"]
            sole_grant, _ = runners.grant(sole_project, sole_bot, 7)
            result = module.retire_or_delete_actor(
                store, sole_project, sole_bot, owner, sole_external,
                grant_id=sole_grant["grantId"], link_created=True)
            self.assertEqual(result, "deleted")
            self.assertIsNone(store.db.execute(
                "SELECT 1 FROM actors WHERE id=?", (sole_bot,)).fetchone())
            self.assertIsNone(store.db.execute(
                "SELECT 1 FROM runner_grants WHERE id=?", (sole_grant["grantId"],)).fetchone())
            self.assertIsNone(store.db.execute(
                "SELECT 1 FROM control_bots WHERE project=? AND bot=?",
                (sole_project, sole_bot)).fetchone())

            legacy_bot, legacy_external = make_bot("Existing Link")
            legacy_project = supervisor.create_project(
                owner, "Existing link project", [legacy_bot])["projectId"]
            legacy_grant, _ = runners.grant(legacy_project, legacy_bot, 7)
            result = module.retire_or_delete_actor(
                store, legacy_project, legacy_bot, owner, legacy_external,
                grant_id=legacy_grant["grantId"], link_created=False)
            self.assertEqual(result, "preserved")
            self.assertIsNone(store.db.execute(
                "SELECT 1 FROM runner_grants WHERE id=?",
                (legacy_grant["grantId"],)).fetchone())
            self.assertIsNotNone(store.db.execute(
                "SELECT 1 FROM control_bots WHERE project=? AND bot=?",
                (legacy_project, legacy_bot)).fetchone())
            self.assertIsNotNone(store.db.execute(
                "SELECT 1 FROM actors WHERE id=?", (legacy_bot,)).fetchone())
        finally:
            store.db.close()
        self.events.append({
            "name": "grant-scoped-rollback",
            "result": "PASS",
            "secondGrantPreserved": True,
            "adoptedActorEnabled": True,
            "preexistingLinkPreserved": True,
        })

    def test_cold_add_falls_back_when_hot_controller_is_unavailable(self):
        self.init_two_partners()
        started = self.run_preview("start", env=synthetic_env())
        self.started = True
        existing_pids = {item["index"]: item["pid"] for item in started["real"]["runners"]}
        hot_pid = started["hotAdd"]["pid"]
        os.kill(hot_pid, signal.SIGKILL)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and Path(f"/proc/{hot_pid}").exists():
            time.sleep(0.1)
        opener, base = self.login()
        status, added = self.ui_call(opener, base, "POST", "/api/preview/partners",
                                     {"name": "Cold C"})
        self.assertEqual(status, 200, added)
        self.assertFalse(added["runnerStarted"], added)
        self.assertTrue(added["restartRequired"], added)
        record = json.loads((self.home / "run.json").read_text())
        self.assertEqual(len(record["runners"]), 2)
        runners_by_index = {item["index"]: item for item in record["runners"]}
        for index, pid in existing_pids.items():
            self.assertEqual(runners_by_index[index]["pid"], pid)
            self.assertTrue(Path(f"/proc/{pid}").exists())
        config = json.loads((self.home / "config.json").read_text())
        self.assertEqual(len(config["real"]["partners"]), 3)
        self.assertTrue((self.home / "runner" / "partners" / "partner-3.token").is_file())
        stopped = self.run_preview("stop")
        self.started = False
        self.assertEqual(sorted(stopped["stoppedRunners"]), [1, 2])
        self.events.append({
            "name": "cold-add-fallback",
            "result": "PASS",
            "runnerStarted": False,
            "restartRequired": True,
            "existingRunnersPreserved": True,
        })

    def test_committed_add_output_failure_never_rolls_back(self):
        from unittest import mock
        launcher = load_launcher_module()
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        partner_id = str(uuid.uuid4())
        config = {
            "real": {"enabled": True, "partners": [{
                "index": 1, "partnerId": partner_id, "partnerName": "Existing",
            }]},
            "python": PYTHON,
        }
        record = {"runnerMode": "enabled", "pid": 111,
                  "runners": [{"index": 1, "pid": 99999, "partnerName": "Existing"}]}
        stopped = []
        started = []
        args = types.SimpleNamespace(data_dir=str(self.home), name="Existing",
                                     python=PYTHON, json=True, no_runner=False)
        with mock.patch.multiple(
                launcher,
                load_config=lambda home: config,
                record_state=lambda home: (record, "verified"),
                run_add_script=lambda home, python, name=None, remove_partner_id=None: {
                    "existing": True, "partnerId": partner_id},
                sync_ui_state=lambda home, real: None,
                inherited_model_env=lambda: {},
                runner_process_state=lambda pid, home, index: "verified",
                start_runner=lambda *a, **k: started.append(1) or {},
                stop_process=lambda pid, timeout: stopped.append(pid) or True,
                emit=lambda *a, **k: (_ for _ in ()).throw(OSError("broken output")),
        ):
            with self.assertRaises(launcher.PreviewError) as raised:
                launcher.command_add_partner(args)
        self.assertIn("已提交", str(raised.exception))
        self.assertEqual(started, [])
        self.assertEqual(stopped, [], "committed output failure rolled back a runner")
        committed_record = json.loads((self.home / "run.json").read_text())
        self.assertEqual(committed_record["runners"][0]["pid"], 99999)
        self.events.append({
            "name": "committed-output-failure",
            "result": "PASS",
            "rolledBack": False,
            "registryPreserved": True,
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
        self.assertTrue(stopped["hotAddStopped"], stopped)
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
