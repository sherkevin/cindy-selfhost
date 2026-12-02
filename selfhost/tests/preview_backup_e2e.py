"""End-to-end backup and restore acceptance for the preview profile.

Only synthetic, operator-owned temporary profiles are used. The test covers a
stopped preview with account/group/message/partner/completed task, backup
verification, restore to a new directory, start and read-back over normal HTTP
and UI routes, source immutability, credential reissue, corrupt archive refusal,
target-exists refusal, interrupted-restore resume and real-mode grant rotation.
"""
import hashlib
import json
import fcntl
import os
import signal
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import tarfile
import time
import unittest
import urllib.error
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "selfhost" / "chat"))
from store import Store, digest  # noqa: E402
from supervisor import Supervisor  # noqa: E402
LAUNCHER = ROOT / "selfhost" / "deploy" / "preview-release.py"
PYTHON = os.environ.get("CINDY_PREVIEW_PYTHON") or sys.executable
CLAUDE = os.environ.get("CINDY_PREVIEW_CLAUDE") or "/media/data3/dengkw/ai-stack/bin/claude"


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def tree_hashes(path):
    result = {}
    for item in sorted(Path(path).rglob("*")):
        if item.is_file():
            result[str(item.relative_to(path))] = sha256(item.read_bytes())
    return result


def body_has_restore_error(body):
    return isinstance(body, dict) and any(
        word in str(body.get("error", "")) for word in ("恢复", "已存在", "进行中"))


class PreviewBackupTest(unittest.TestCase):
    evidence = []

    def test_restore_recruitment_templates_and_room_slots(self):
        from recruitment import Recruitment
        from runner_api import RunnerAPI

        self.cli("init", self.source, "--name", "Recruitment owner", "--port", str(self.port),
                 "--ui-port", str(self.ui_port), "--real", "--claude", sys.executable,
                 "--partner", "Room partner")
        config = json.loads((self.source / "config.json").read_text())
        project = config["real"]["projectId"]
        partner = config["real"]["partners"][0]
        store = Store(config["database"])
        try:
            api = Recruitment(store, RunnerAPI(store))
            supervisor = Supervisor(store)
            with store.transaction(True):
                api.limit(project, 4)
                host, _ = api.add_host(project, "Retired host", 2)
                api.add_template(project, "qa", "QA engineer", host, "claude")
                grant = store.db.execute("SELECT id,expires FROM runner_grants WHERE project=? AND bot=?",
                                         (project, partner["partnerId"])).fetchone()
                room = supervisor.create_room(supervisor.project(project), {
                    "name": "Room-scoped QA", "memberIds": [partner["partnerId"]],
                    "leaderId": partner["partnerId"]})["roomId"]
                store.db.execute("""INSERT INTO recruit_slots(id,host,bot,room,grant_id,op,worker,offers,expires,released)
                                    VALUES(?,?,?,?,?,'fixture','local','[]',?,0)""",
                                 (str(uuid.uuid4()), host, partner["partnerId"], room, grant[0], grant[1]))
        finally:
            store.db.close()
        self.cli("backup", self.source, "--output", str(self.archive))
        self.cli("restore", self.target, "--archive", str(self.archive))
        restored = json.loads((self.target / "config.json").read_text())
        audit = json.loads((self.target / "restore-audit.json").read_text())["reissued"]
        self.assertEqual(audit["runnerGrants"], 0)
        self.assertTrue(any(d.get("status") == "requires-recruitment" and d.get("room") == room
                            for d in audit["details"]))
        with sqlite3.connect(restored["database"]) as db:
            self.assertEqual(list(db.execute("PRAGMA foreign_key_check")), [])
            self.assertEqual(db.execute("""SELECT t.host,h.secret,h.expires FROM recruit_templates t
                                           JOIN recruit_hosts h ON t.host=h.id WHERE t.key='qa'""").fetchone(),
                             (host, None, 0))

    def setUp(self):
        parent = os.environ.get("CINDY_PREVIEW_BACKUP_TMP") or tempfile.gettempdir()
        self.folder = tempfile.TemporaryDirectory(prefix="cindy-preview-backup-", dir=parent)
        self.addCleanup(self.folder.cleanup)
        self.base = Path(self.folder.name)
        self.source = self.base / "source profile"
        self.target = self.base / "restored profile"
        self.archive = self.base / "backup archive.tar.gz"
        self.port = free_port()
        self.ui_port = free_port()
        while self.ui_port == self.port:
            self.ui_port = free_port()
        self.env = {**os.environ, "CINDY_PREVIEW_PYTHON": PYTHON}
        self.started_target = False

    def tearDown(self):
        if self.started_target:
            self.cli("stop", self.target, expect=0)
            self.started_target = False

    def cli(self, command, data_dir=None, *arguments, expect=0):
        argv = [PYTHON, str(LAUNCHER), command]
        if data_dir is not None:
            argv += ["--data-dir", str(data_dir)]
        argv += list(arguments) + ["--json"]
        process = subprocess.run(argv, capture_output=True, text=True,
                                 timeout=240, env=self.env)
        self.assertEqual(process.returncode, expect,
                         f"{command} exit {process.returncode}\n{process.stdout}\n{process.stderr}")
        try:
            return json.loads(process.stdout)
        except ValueError:
            self.fail(f"{command} did not return JSON:\n{process.stdout}\n{process.stderr}")

    def launch(self, command, data_dir=None, *arguments):
        argv = [PYTHON, str(LAUNCHER), command]
        if data_dir is not None:
            argv += ["--data-dir", str(data_dir)]
        argv += list(arguments) + ["--json"]
        return subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, env=self.env)

    def finish(self, process):
        stdout, stderr = process.communicate(timeout=240)
        try:
            body = json.loads(stdout)
        except ValueError:
            body = None
        return process.returncode, body, stderr

    def init_source(self):
        result = self.cli("init", self.source, "--name", "Backup owner",
                          "--port", str(self.port), "--ui-port", str(self.ui_port))
        self.assertTrue(result["ok"], result)
        self.cli("start", self.source)
        self.cli("smoke", self.source)
        self.cli("stop", self.source)

    def ui_login(self, target):
        config = json.loads((target / "config.json").read_text())
        base = f"http://127.0.0.1:{config['uiPort']}"
        code = (target / "ui-code").read_text().strip()
        import http.cookiejar
        jar = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

        def call(method, path, body=None):
            data = json.dumps(body).encode() if body is not None else None
            headers = {"Content-Type": "application/json"}
            if method == "POST":
                headers["Origin"] = base
            request = urllib.request.Request(base + path, data=data,
                                             headers=headers, method=method)
            try:
                with opener.open(request, timeout=15) as response:
                    return response.status, json.loads(response.read().decode())
            except urllib.error.HTTPError as error:
                return error.code, json.loads(error.read().decode())
        status, body = call("POST", "/api/login", {"code": code})
        self.assertEqual(status, 200, body)
        return call

    def test_archive_contains_final_sanitized_snapshot(self):
        self.init_source()
        marker = "SYNTHETIC-SANITIZE-MARKER-" + uuid.uuid4().hex
        database = self.source / "data" / "preview.sqlite"
        connection = sqlite3.connect(database)
        try:
            connection.execute(
                "INSERT OR REPLACE INTO login_limits(bucket,start,count) VALUES(?,?,?)",
                (marker, int(time.time()), 7))
            connection.commit()
        finally:
            connection.close()
        source_hashes = tree_hashes(self.source)
        created = self.cli("backup", self.source, "--output", str(self.archive))
        self.assertTrue(created["ok"], created)
        with tarfile.open(self.archive) as tar:
            member = tar.extractfile("profile/data/preview.sqlite")
            self.assertIsNotNone(member)
            archived = member.read()
        self.assertNotIn(marker.encode(), archived,
                         "archive contains pre-sanitize bytes")
        with tarfile.open(self.archive) as tar:
            manifest = json.loads(tar.extractfile("manifest.json").read().decode())
        record = next(item for item in manifest["files"]
                      if item["path"] == "data/preview.sqlite")
        self.assertEqual(sha256(archived), record["sha256"])
        self.assertEqual(len(archived), record["size"])
        restored = self.cli("restore", None, "--archive", str(self.archive),
                            "--data-dir", str(self.target))
        self.assertTrue(restored["ok"], restored)
        self.assertEqual(restored["counts"], manifest["counts"])
        connection = sqlite3.connect(self.target / "data" / "preview.sqlite")
        try:
            self.assertEqual(connection.execute(
                "SELECT count(*) FROM login_limits WHERE bucket=?", (marker,)).fetchone()[0], 0)
        finally:
            connection.close()
        # The read-only source copy (including its synthetic marker) is untouched.
        self.assertEqual(tree_hashes(self.source), source_hashes)
        connection = sqlite3.connect(database)
        try:
            self.assertEqual(connection.execute(
                "SELECT count(*) FROM login_limits WHERE bucket=?", (marker,)).fetchone()[0], 1)
        finally:
            connection.close()
        self.evidence.append({
            "name": "archive-final-snapshot",
            "result": "PASS",
            "archiveDbSha256": record["sha256"],
            "archiveMarkerAbsent": True,
            "restoredMarkerAbsent": True,
        })

    def test_backup_restore_full_journey(self):
        self.init_source()
        self.cli("start", self.source)
        self.cli("backup", self.source, "--output", str(self.archive), expect=2)
        self.cli("stop", self.source)
        source_hashes = tree_hashes(self.source)
        created = self.cli("backup", self.source, "--output", str(self.archive))
        self.assertTrue(created["ok"], created)
        self.assertTrue(self.archive.is_file())
        self.assertEqual(self.archive.stat().st_mode & 0o777, 0o600)
        self.assertGreaterEqual(created["counts"]["completedTasks"], 1)
        self.assertEqual(created["counts"]["rooms"], 1)
        self.assertEqual(created["counts"]["messages"], 2)
        self.cli("backup", self.source, "--output", str(self.archive), expect=2)

        verified = self.cli("backup-verify", None, "--archive", str(self.archive))
        self.assertTrue(verified["ok"], verified)
        self.assertEqual(verified["formatVersion"], 1)
        with tarfile.open(self.archive) as tar:
            names = {member.name for member in tar.getmembers()}
        joined = "\n".join(sorted(names))
        self.assertIn("profile/config.json", names)
        self.assertIn("profile/data/preview.sqlite", names)
        self.assertIn("profile/smoke.json", names)
        self.assertNotIn("account.json", joined)
        self.assertNotIn("run.json", joined)
        self.assertNotIn(".token", joined)
        self.assertNotIn("ui-code", joined)
        self.assertNotIn("lifecycle.lock", joined)
        self.assertNotIn("model-settings.json", joined)
        self.assertNotIn("/state/", joined)
        self.assertNotIn("logs/", joined)

        restored = self.cli("restore", None, "--archive", str(self.archive),
                            "--data-dir", str(self.target))
        self.assertTrue(restored["ok"], restored)
        self.assertFalse((self.target / ".restore-in-progress.json").exists())
        self.assertTrue((self.target / "restore-audit.json").is_file())
        self.assertTrue((self.target / "backup-manifest.json").is_file())
        self.assertEqual((self.target.stat().st_mode & 0o777), 0o700)
        for relative in ("account.json", "config.json", "data/preview.sqlite",
                         "restore-audit.json", "backup-manifest.json"):
            self.assertEqual((self.target / relative).stat().st_mode & 0o777, 0o600)
        audit = json.loads((self.target / "restore-audit.json").read_text())
        self.assertEqual(audit["formatVersion"], 1)
        connection = sqlite3.connect(self.target / "data" / "preview.sqlite")
        try:
            for table in ("runner_leases", "runner_operations", "work_claims",
                          "login_sessions", "login_codes"):
                if connection.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                        (table,)).fetchone():
                    self.assertEqual(connection.execute(
                        f"SELECT count(*) FROM {table}").fetchone()[0], 0, table)
            active = connection.execute(
                "SELECT count(*) FROM group_work WHERE status IN "
                "('queued','running','stopping','needs_input')").fetchone()[0]
            self.assertEqual(active, 0)
            self.assertGreaterEqual(connection.execute(
                "SELECT count(*) FROM group_work WHERE status='completed'").fetchone()[0], 1)
        finally:
            connection.close()
        self.assertFalse((self.source / "run.json").exists())
        self.assertTrue(audit["reissued"]["accountCredential"])
        self.assertIn("versionNotes", audit)
        self.assertEqual(tree_hashes(self.source), source_hashes,
                         "backup/restore modified the source profile")

        old_token = json.loads((self.source / "account.json").read_text())["token"]
        new_token = json.loads((self.target / "account.json").read_text())["token"]
        self.assertNotEqual(old_token, new_token, "restore reused the source credential")
        self.cli("start", self.target)
        self.started_target = True
        status = self.cli("status", self.target)
        self.assertTrue(status["ok"], status)
        self.assertTrue(status["authenticated"], status)
        self.assertTrue(status["ui"]["healthy"], status)
        check = self.cli("smoke", self.target, "--check")
        self.assertTrue(check["ok"], check)
        self.assertTrue(check["messagesPresent"], check)

        config = json.loads((self.target / "config.json").read_text())
        base = f"http://127.0.0.1:{config['port']}"

        def me(token):
            request = urllib.request.Request(base + "/v1/me",
                                             headers={"Authorization": "Bearer " + token})
            try:
                with urllib.request.urlopen(request, timeout=10) as response:
                    return response.status
            except urllib.error.HTTPError as error:
                return error.code
        self.assertEqual(me(old_token), 401, "old local credential still works")
        self.assertEqual(me(new_token), 200)

        call = self.ui_login(self.target)
        status_code, session = call("GET", "/api/session")
        self.assertEqual(status_code, 200)
        self.assertTrue(session["authenticated"])
        status_code, groups = call("POST", "/api/rpc", {"action": "groups", "args": []})
        self.assertEqual(status_code, 200)
        self.assertEqual(len(groups["groups"]), 1)
        self.assertIn("Preview smoke", groups["groups"][0]["name"])
        self.assertEqual(len(groups["groups"][0]["messages"]), 2)
        self.cli("stop", self.target)
        self.started_target = False
        self.assertEqual(tree_hashes(self.source), source_hashes,
                         "restored run modified the source profile")

        # Corrupt archive is refused before target changes.
        corrupt = self.base / "corrupt.tar.gz"
        corrupt.write_bytes(self.archive.read_bytes()[:self.archive.stat().st_size // 2])
        self.cli("backup-verify", None, "--archive", str(corrupt), expect=2)
        corrupt_target = self.base / "corrupt target"
        self.cli("restore", None, "--archive", str(corrupt),
                 "--data-dir", str(corrupt_target), expect=2)
        self.assertFalse(corrupt_target.exists())

        # Existing non-empty target is refused and preserved.
        existing = self.base / "existing target"
        existing.mkdir(mode=0o700)
        marker_file = existing / "keep.txt"
        marker_file.write_text("keep", encoding="utf-8")
        self.cli("restore", None, "--archive", str(self.archive),
                 "--data-dir", str(existing), expect=2)
        self.assertEqual(marker_file.read_text(encoding="utf-8"), "keep")

        # An interrupted restore resumes from its marker and replaces partial state.
        resumed = self.base / "resumed target"
        resumed.mkdir(mode=0o700)
        (resumed / ".restore-in-progress.json").write_text(json.dumps({
            "formatVersion": 1, "tool": "cindy-preview-backup",
            "archiveSha256": created["archiveSha256"],
            "startedAt": "2026-12-02T00:00:00+0000",
        }) + "\n", encoding="utf-8")
        (resumed / "config.json").write_text("{broken", encoding="utf-8")
        result = self.cli("restore", None, "--archive", str(self.archive),
                          "--data-dir", str(resumed))
        self.assertTrue(result["ok"], result)
        self.assertFalse((resumed / ".restore-in-progress.json").exists())
        self.assertTrue((resumed / "restore-audit.json").is_file())
        self.assertTrue(json.loads((resumed / "config.json").read_text()))
        self.assertEqual(tree_hashes(self.source), source_hashes)
        self.assertTrue(all(sha256((self.source / relative).read_bytes()) == expected
                            for relative, expected in source_hashes.items()))
        self.evidence.append({
            "name": "full-journey",
            "result": "PASS",
            "archiveSha256": created["archiveSha256"],
            "counts": created["counts"],
            "sourceUnchanged": True,
            "oldTokenRejected": True,
            "newTokenWorks": True,
            "uiGroups": 1,
            "messages": 2,
            "completedTasks": created["counts"]["completedTasks"],
            "corruptRejected": True,
            "existingTargetRefused": True,
            "interruptedResume": True,
        })

    def test_two_restores_same_target_are_serialized(self):
        self.init_source()
        source_hashes = tree_hashes(self.source)
        created = self.cli("backup", self.source, "--output", str(self.archive))
        self.assertTrue(created["ok"], created)
        self.target.mkdir(mode=0o700, parents=True)
        lock_path = self.target / "lifecycle.lock"
        descriptor = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        processes = []
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            processes = [
                self.launch("restore", None, "--archive", str(self.archive),
                            "--data-dir", str(self.target))
                for _ in range(2)
            ]
            time.sleep(0.5)
            self.assertTrue(all(process.poll() is None for process in processes),
                            "a restore ignored the destination lifecycle lock")
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
            os.close(descriptor)
        results = [self.finish(process) for process in processes]
        codes = sorted(rc for rc, _, _ in results)
        self.assertEqual(codes, [0, 2], results)
        failed = next(body for rc, body, _ in results if rc == 2)
        self.assertTrue(body_has_restore_error(failed), failed)
        self.assertFalse((self.target / ".restore-in-progress.json").exists())
        self.assertTrue((self.target / "restore-audit.json").is_file())
        self.assertEqual(tree_hashes(self.source), source_hashes,
                         "concurrent restore modified the source profile")
        self.evidence.append({
            "name": "two-restores-same-target",
            "result": "PASS",
            "successes": 1,
            "refusals": 1,
            "markerRemoved": True,
            "sourceUnchanged": True,
        })

    def test_real_mid_restore_interruption_resumes(self):
        self.init_source()
        source_hashes = tree_hashes(self.source)
        created = self.cli("backup", self.source, "--output", str(self.archive))
        self.assertTrue(created["ok"], created)
        interrupted = None
        for attempt in range(10):
            candidate = self.base / f"interrupted target {attempt}"
            process = self.launch("restore", None, "--archive", str(self.archive),
                                  "--data-dir", str(candidate))
            marker = candidate / ".restore-in-progress.json"
            deadline = time.monotonic() + 5
            paused = False
            while time.monotonic() < deadline:
                if marker.exists() and process.poll() is None:
                    try:
                        os.kill(process.pid, signal.SIGSTOP)
                        paused = True
                    except ProcessLookupError:
                        pass
                    if marker.exists() and process.poll() is None:
                        try:
                            os.kill(process.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        process.communicate(timeout=10)
                        if marker.exists():
                            interrupted = candidate
                        break
                    if paused:
                        try:
                            os.kill(process.pid, signal.SIGCONT)
                        except ProcessLookupError:
                            pass
                        paused = False
                if process.poll() is not None:
                    break
                time.sleep(0.002)
            if interrupted is not None:
                break
            if process.poll() is None:
                try:
                    os.kill(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            process.communicate(timeout=10)
        self.assertIsNotNone(interrupted, "could not interrupt a restore mid-write")
        self.assertTrue((interrupted / ".restore-in-progress.json").exists())
        resumed = self.cli("restore", None, "--archive", str(self.archive),
                           "--data-dir", str(interrupted))
        self.assertTrue(resumed["ok"], resumed)
        self.assertFalse((interrupted / ".restore-in-progress.json").exists())
        self.assertTrue((interrupted / "restore-audit.json").is_file())
        self.cli("start", interrupted)
        self.started_target = True
        status = self.cli("status", interrupted)
        self.assertTrue(status["ok"], status)
        self.cli("stop", interrupted)
        self.started_target = False
        self.assertEqual(tree_hashes(self.source), source_hashes,
                         "real interruption/resume modified the source profile")
        self.evidence.append({
            "name": "real-interruption-resume",
            "result": "PASS",
            "killedMidWrite": True,
            "markerSurvived": True,
            "resumeCompleted": True,
            "startedAfterResume": True,
            "sourceUnchanged": True,
        })

    def test_start_refuses_interrupted_restore_then_resume(self):
        self.init_source()
        source_hashes = tree_hashes(self.source)
        created = self.cli("backup", self.source, "--output", str(self.archive))
        self.assertTrue(created["ok"], created)
        self.target.mkdir(mode=0o700, parents=True)
        (self.target / ".restore-in-progress.json").write_text(json.dumps({
            "formatVersion": 1, "tool": "cindy-preview-backup",
            "archiveSha256": created["archiveSha256"],
            "pid": 999999, "startedAt": "2026-12-02T00:00:00+0000",
        }) + "\n", encoding="utf-8")
        (self.target / "config.json").write_text("{broken", encoding="utf-8")
        refused = self.cli("start", self.target, expect=2)
        self.assertIn("恢复", refused["error"])
        self.assertFalse((self.target / "run.json").exists())
        restored = self.cli("restore", None, "--archive", str(self.archive),
                            "--data-dir", str(self.target))
        self.assertTrue(restored["ok"], restored)
        self.assertFalse((self.target / ".restore-in-progress.json").exists())
        self.cli("start", self.target)
        self.started_target = True
        status = self.cli("status", self.target)
        self.assertTrue(status["ok"], status)
        self.cli("stop", self.target)
        self.started_target = False
        self.assertEqual(tree_hashes(self.source), source_hashes,
                         "recovery/start modified the source profile")
        self.evidence.append({
            "name": "start-during-recovery",
            "result": "PASS",
            "startRefusedBeforeResume": True,
            "startedAfterResume": True,
            "sourceUnchanged": True,
        })

    def test_original_web_state_blocks_backup_start_and_stop(self):
        self.init_source()
        sleeper = subprocess.Popen(["sleep", "30"])
        self.addCleanup(lambda: (sleeper.poll() is None and sleeper.kill()))
        fields = (Path(f"/proc/{sleeper.pid}/stat").read_text()
                  .rsplit(") ", 1)[1].split())
        state_dir = self.source / "original-web"
        state_dir.mkdir(mode=0o700, exist_ok=True)
        (state_dir / "state.json").write_text(json.dumps({
            "schemaVersion": 1, "profile": str(self.source),
            "processes": [{"label": "synthetic-original-web", "pid": sleeper.pid,
                           "startTime": fields[19]}],
        }) + "\n", encoding="utf-8")
        for command in ("backup", "start", "stop"):
            arguments = (["--output", str(self.archive)] if command == "backup" else [])
            process = self.launch(command, self.source, *arguments)
            code, body, stderr = self.finish(process)
            self.assertEqual(code, 2, f"{command}: {body} {stderr}")
            self.assertIn("原版网页入口", json.dumps(body, ensure_ascii=False))
        self.assertFalse(self.archive.exists())
        sleeper.kill()
        sleeper.wait(timeout=10)
        (state_dir / "state.json").unlink()
        created = self.cli("backup", self.source, "--output", str(self.archive))
        self.assertTrue(created["ok"], created)
        self.evidence.append({
            "name": "original-web-state-blocks-preview",
            "result": "PASS",
            "backupRefused": True, "startRefused": True, "stopRefused": True,
            "backupAfterStop": True,
        })

    def test_backup_waits_for_original_web_lifecycle_lock(self):
        self.init_source()
        lock_path = self.source / "original-web" / "lifecycle.lock"
        lock_path.parent.mkdir(mode=0o700, exist_ok=True)
        script = (
            "import fcntl,os,sys,time\n"
            "p=sys.argv[1]\n"
            "d=os.open(p,os.O_RDWR|os.O_CREAT,0o600)\n"
            "fcntl.flock(d,fcntl.LOCK_EX)\n"
            "print('locked',flush=True)\n"
            "time.sleep(2.5)\n"
            "fcntl.flock(d,fcntl.LOCK_UN)\n"
        )
        locker = subprocess.Popen([PYTHON, "-c", script, str(lock_path)],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, env=self.env)

        def close_locker():
            if locker.poll() is None:
                locker.kill()
            locker.communicate(timeout=10)

        self.addCleanup(close_locker)
        self.assertEqual(locker.stdout.readline().strip(), "locked")
        began = time.monotonic()
        process = self.launch("backup", self.source, "--output", str(self.archive))
        code, body, stderr = self.finish(process)
        elapsed = time.monotonic() - began
        self.assertEqual(code, 0, stderr)
        self.assertTrue(body["ok"], body)
        self.assertGreaterEqual(elapsed, 1.5,
                                "backup did not wait for original-web's lock")
        self.assertEqual(locker.wait(timeout=10), 0)
        self.evidence.append({
            "name": "backup-waits-original-web-lock",
            "result": "PASS",
            "waitedSeconds": round(elapsed, 2),
        })

    def test_backup_waits_for_start_and_refuses_running_source(self):
        self.init_source()
        start_process = self.launch("start", self.source)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not (self.source / "run.json").exists():
            time.sleep(0.05)
        self.assertTrue((self.source / "run.json").exists())
        backup_process = self.launch("backup", self.source, "--output", str(self.archive))
        start_result = self.finish(start_process)
        backup_result = self.finish(backup_process)
        self.assertEqual(start_result[0], 0, start_result)
        self.assertEqual(backup_result[0], 2, backup_result)
        self.assertIn("stop", backup_result[1]["error"])
        self.cli("stop", self.source)
        self.evidence.append({
            "name": "backup-vs-start",
            "result": "PASS",
            "backupWaited": True,
            "runningSourceRefused": True,
        })

    def test_backup_and_add_partner_are_consistent(self):
        if not Path(CLAUDE).is_file() or not shutil.which("node"):
            self.skipTest("native Claude Code or Node unavailable")
        created = self.cli("init", self.source, "--name", "Concurrent backup owner",
                           "--port", str(self.port), "--ui-port", str(self.ui_port),
                           "--real", "--claude", CLAUDE,
                           "--partner", "Engineer A")
        self.assertTrue(created["ok"], created)
        add_process = self.launch("add-partner", self.source, "--name", "Engineer B",
                                  "--no-runner")
        backup_process = self.launch("backup", self.source, "--output", str(self.archive))
        add_result = self.finish(add_process)
        backup_result = self.finish(backup_process)
        self.assertEqual(add_result[0], 0, add_result)
        self.assertEqual(backup_result[0], 0, backup_result)
        self.cli("restore", None, "--archive", str(self.archive),
                 "--data-dir", str(self.target))
        config = json.loads((self.target / "config.json").read_text())
        archived_partners = config["real"]["partners"]
        connection = sqlite3.connect(self.target / "data" / "preview.sqlite")
        try:
            project = config["real"]["projectId"]
            database_partners = connection.execute(
                "SELECT count(*) FROM control_bots WHERE project=?", (project,)).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(len(archived_partners), database_partners)
        self.assertIn(len(archived_partners), (1, 2))
        source_config = json.loads((self.source / "config.json").read_text())
        self.assertEqual(len(source_config["real"]["partners"]), 2)
        self.evidence.append({
            "name": "backup-vs-add-partner",
            "result": "PASS",
            "archivedPartners": len(archived_partners),
            "configAndDatabaseConsistent": True,
            "sourceFinalPartners": 2,
        })

    def test_restore_preserves_room_scope_and_expiry(self):
        if not Path(CLAUDE).is_file() or not shutil.which("node"):
            self.skipTest("native Claude Code or Node unavailable")
        created = self.cli("init", self.source, "--name", "Scope owner",
                           "--port", str(self.port), "--ui-port", str(self.ui_port),
                           "--real", "--claude", CLAUDE, "--partner", "Room partner")
        self.assertTrue(created["ok"], created)
        self.cli("start", self.source, "--no-runner")
        self.cli("stop", self.source)
        config_path = self.source / "config.json"
        config = json.loads(config_path.read_text())
        real = config["real"]
        project = real["projectId"]
        partner = real["partners"][0]
        store = Store(self.source / "data" / "preview.sqlite")
        try:
            supervisor = Supervisor(store)
            project_row = supervisor.project(project)
            room = supervisor.create_room(project_row, {
                "name": "Restored room", "memberIds": [partner["partnerId"]],
                "leaderId": partner["partnerId"]})["roomId"]
            manager = store.db.execute(
                "SELECT id,expires FROM control_grants WHERE project=? AND role='manager' "
                "AND token_hash IS NOT NULL ORDER BY expires DESC LIMIT 1",
                (project,)).fetchone()
            supervisor.dispatch(project_row, room, {"id": manager[0]}, {
                "targetId": partner["partnerId"],
                "text": "Message that must survive restore"})
            grant_id, secret = str(uuid.uuid4()), "rnr_" + uuid.uuid4().hex
            columns = {row[1] for row in store.db.execute(
                "PRAGMA table_info(runner_grants)")}
            if "room" not in columns:
                store.db.execute(
                    "ALTER TABLE runner_grants ADD COLUMN room TEXT REFERENCES control_rooms(room)")
            store.db.execute(
                "INSERT INTO runner_grants(id,project,bot,token_hash,expires,room) "
                "VALUES(?,?,?,?,?,?)",
                (grant_id, project, partner["partnerId"], digest(secret),
                 int(time.time()) + 3 * 86400, room))
            old_token = Path(partner["tokenFile"]).read_text().strip()
            old = store.db.execute("SELECT id FROM runner_grants WHERE token_hash=?",
                                   (digest(old_token),)).fetchone()
            self.assertIsNotNone(old)
            store.db.execute("UPDATE runner_grants SET token_hash=NULL WHERE id=?", (old[0],))
            Path(partner["tokenFile"]).write_text(secret + "\n", encoding="utf-8")
            os.chmod(partner["tokenFile"], 0o600)
            partner["runnerGrantId"] = old[0]  # stale hint must not beat the token mapping
            config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n")
            grant_expires = store.db.execute(
                "SELECT expires FROM runner_grants WHERE id=?", (grant_id,)).fetchone()[0]
            manager_expires = manager[1]
            store.db.commit()
        finally:
            store.db.close()
        source_hashes = tree_hashes(self.source)
        backup = self.cli("backup", self.source, "--output", str(self.archive))
        self.assertTrue(backup["ok"], backup)
        with tarfile.open(self.archive) as tar:
            manifest = json.loads(tar.extractfile("manifest.json").read().decode())
        self.assertEqual(manifest["grants"]["runners"][0]["status"], "valid")
        self.assertEqual(manifest["grants"]["runners"][0]["scope"], "room")
        self.assertEqual(manifest["grants"]["runners"][0]["room"], room)
        restored = self.cli("restore", None, "--archive", str(self.archive),
                            "--data-dir", str(self.target))
        self.assertTrue(restored["ok"], restored)
        audit = json.loads((self.target / "restore-audit.json").read_text())
        self.assertTrue(audit["reissued"]["managerGrant"], audit)
        self.assertEqual(audit["reissued"]["runnerGrants"], 1, audit)
        self.assertEqual(audit["reissued"]["details"][1]["scope"], "room", audit)
        target_config = json.loads((self.target / "config.json").read_text())
        target_partner = target_config["real"]["partners"][0]
        self.assertNotEqual(target_partner["runnerGrantId"], grant_id)
        self.assertEqual(target_partner["grantRoom"], room)
        self.assertEqual(target_partner["grantExpires"], grant_expires)
        target_token = Path(target_partner["tokenFile"]).read_text().strip()
        connection = sqlite3.connect(self.target / "data" / "preview.sqlite")
        try:
            row = connection.execute(
                "SELECT id,project,bot,expires,room FROM runner_grants "
                "WHERE token_hash=? AND expires>?", (digest(target_token), int(time.time()))).fetchone()
            self.assertIsNotNone(row, "restored runner token has no valid grant")
            self.assertEqual(row[3], grant_expires)
            self.assertEqual(row[4], room, "room grant was expanded to project scope")
            self.assertEqual(connection.execute(
                "SELECT count(*) FROM runner_grants WHERE project=? AND bot=? AND room IS NULL "
                "AND token_hash IS NOT NULL AND expires>?",
                (project, partner["partnerId"], int(time.time()))).fetchone()[0], 0)
            manager_row = connection.execute(
                "SELECT expires,role FROM control_grants WHERE token_hash=? AND expires>?",
                (digest((self.target / "runner" / "partners" / "manager.token")
                        .read_text().strip()), int(time.time()))).fetchone()
            self.assertIsNotNone(manager_row)
            self.assertEqual(manager_row[0], manager_expires)
            self.assertEqual(manager_row[1], "manager")
            self.assertEqual(connection.execute(
                "SELECT count(*) FROM control_tasks WHERE room=?", (room,)).fetchone()[0], 1)
        finally:
            connection.close()
        self.cli("start", self.target, "--no-runner")
        self.started_target = True
        status = self.cli("status", self.target)
        self.assertTrue(status["ok"], status)
        self.cli("stop", self.target)
        self.started_target = False
        self.assertEqual(tree_hashes(self.source), source_hashes)
        self.evidence.append({
            "name": "grant-room-scope-and-expiry",
            "result": "PASS",
            "sourceExpiry": grant_expires,
            "restoredExpiry": grant_expires,
            "restoredRoom": room,
            "managerExpiryPreserved": True,
        })

    def test_restore_does_not_reissue_revoked_expired_or_legacy_grants(self):
        if not Path(CLAUDE).is_file() or not shutil.which("node"):
            self.skipTest("native Claude Code or Node unavailable")
        created = self.cli("init", self.source, "--name", "Revoked owner",
                           "--port", str(self.port), "--ui-port", str(self.ui_port),
                           "--real", "--claude", CLAUDE,
                           "--partner", "Revoked partner", "--partner", "Expired partner")
        self.assertTrue(created["ok"], created)
        self.cli("start", self.source, "--no-runner")
        self.cli("stop", self.source)
        config_path = self.source / "config.json"
        config = json.loads(config_path.read_text())
        real = config["real"]
        project = real["projectId"]
        now = int(time.time())
        store = Store(self.source / "data" / "preview.sqlite")
        try:
            store.db.execute("UPDATE control_grants SET token_hash=NULL WHERE project=?",
                             (project,))
            first = real["partners"][0]
            second = real["partners"][1]
            first_token = Path(first["tokenFile"]).read_text().strip()
            first_grant = store.db.execute(
                "SELECT id FROM runner_grants WHERE token_hash=?",
                (digest(first_token),)).fetchone()[0]
            store.db.execute("UPDATE runner_grants SET token_hash=NULL WHERE id=?",
                             (first_grant,))
            second_token = Path(second["tokenFile"]).read_text().strip()
            second_grant = store.db.execute(
                "SELECT id FROM runner_grants WHERE token_hash=?",
                (digest(second_token),)).fetchone()[0]
            store.db.execute("UPDATE runner_grants SET expires=? WHERE id=?",
                             (now - 10, second_grant))
            first["runnerGrantId"] = first_grant
            second["runnerGrantId"] = second_grant
            config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n")
            store.db.commit()
        finally:
            store.db.close()
        source_hashes = tree_hashes(self.source)
        backup = self.cli("backup", self.source, "--output", str(self.archive))
        self.assertTrue(backup["ok"], backup)
        with tarfile.open(self.archive) as tar:
            manifest = json.loads(tar.extractfile("manifest.json").read().decode())
        self.assertIn(manifest["grants"]["manager"].get("status"),
                      ("unmapped", "revoked", "missing"))
        statuses = {entry["index"]: entry["status"] for entry in manifest["grants"]["runners"]}
        self.assertEqual(statuses, {1: "revoked", 2: "expired"})
        restored = self.cli("restore", None, "--archive", str(self.archive),
                            "--data-dir", str(self.target))
        self.assertTrue(restored["ok"], restored)
        audit = json.loads((self.target / "restore-audit.json").read_text())
        self.assertFalse(audit["reissued"]["managerGrant"])
        self.assertEqual(audit["reissued"]["runnerGrants"], 0)
        self.assertTrue(audit["reissued"]["reauthorizationRequired"], audit)
        self.assertFalse((self.target / "runner" / "partners" / "manager.token").exists())
        self.assertFalse((self.target / "runner" / "partners" / "partner-1.token").exists())
        self.assertFalse((self.target / "runner" / "partners" / "partner-2.token").exists())
        connection = sqlite3.connect(self.target / "data" / "preview.sqlite")
        try:
            self.assertEqual(connection.execute(
                "SELECT count(*) FROM control_grants WHERE token_hash IS NOT NULL").fetchone()[0], 0)
            self.assertEqual(connection.execute(
                "SELECT count(*) FROM runner_grants WHERE token_hash IS NOT NULL").fetchone()[0], 0)
            self.assertEqual(connection.execute(
                "SELECT count(*) FROM runner_grants WHERE id IN (?,?)",
                (first_grant, second_grant)).fetchone()[0], 2)
        finally:
            connection.close()
        # A backup-format-1 archive from before grant metadata exists is treated
        # as unmappable: it never gets a default 30-day project grant.
        legacy = self.base / "legacy.tar.gz"
        import io
        with tarfile.open(self.archive) as source_tar, tarfile.open(legacy, "w:gz") as target_tar:
            for member in source_tar.getmembers():
                stream = source_tar.extractfile(member)
                data = stream.read() if stream else b""
                if member.name == "manifest.json":
                    value = json.loads(data.decode())
                    value.pop("grants", None)
                    data = (json.dumps(value, ensure_ascii=False, sort_keys=True,
                                       indent=2) + "\n").encode()
                    member.size = len(data)
                target_tar.addfile(member, io.BytesIO(data))
        legacy_target = self.base / "legacy target"
        legacy_result = self.cli("restore", None, "--archive", str(legacy),
                                 "--data-dir", str(legacy_target))
        self.assertTrue(legacy_result["ok"], legacy_result)
        legacy_audit = json.loads((legacy_target / "restore-audit.json").read_text())
        self.assertTrue(legacy_audit["reissued"]["legacyGrantMetadata"])
        self.assertTrue(legacy_audit["reissued"]["reauthorizationRequired"])
        self.assertFalse(legacy_audit["reissued"]["managerGrant"])
        self.assertEqual(legacy_audit["reissued"]["runnerGrants"], 0)
        self.assertFalse((legacy_target / "runner" / "partners" / "manager.token").exists())
        self.assertEqual(tree_hashes(self.source), source_hashes)
        self.evidence.append({
            "name": "grant-revoked-expired-legacy",
            "result": "PASS",
            "managerReissued": False,
            "runnerReissued": 0,
            "revokedStatus": "revoked",
            "expiredStatus": "expired",
            "legacyArchiveReauthorizationRequired": True,
        })

    def test_real_mode_credentials_are_reissued(self):
        if not Path(CLAUDE).is_file() or not shutil.which("node"):
            self.skipTest("native Claude Code or Node unavailable")
        created = self.cli("init", self.source, "--name", "Real backup owner",
                           "--port", str(self.port), "--ui-port", str(self.ui_port),
                           "--real", "--claude", CLAUDE,
                           "--partner", "Engineer A")
        self.assertTrue(created["ok"], created)
        # Add a second partner through the hot-add UI path while the real
        # preview runs with --no-runner (no gateway environment needed).
        self.cli("start", self.source, "--no-runner")
        call = self.ui_login(self.source)
        status, added = call("POST", "/api/preview/partners", {"name": "Engineer B"})
        self.assertEqual(status, 200, added)
        self.assertTrue(added["restartRequired"])
        self.cli("stop", self.source)
        source_hashes = tree_hashes(self.source)
        source_tokens = {
            "manager": (self.source / "runner" / "partners" / "manager.token").read_text(),
            "runner1": (self.source / "runner" / "partners" / "partner-1.token").read_text(),
            "runner2": (self.source / "runner" / "partners" / "partner-2.token").read_text(),
        }
        source_connection = sqlite3.connect(self.source / "data" / "preview.sqlite")
        try:
            source_grants = {
                "manager": source_connection.execute(
                    "SELECT id,expires FROM control_grants WHERE token_hash=?",
                    (digest(source_tokens["manager"].strip()),)).fetchone(),
                "runner1": source_connection.execute(
                    "SELECT id,expires FROM runner_grants WHERE token_hash=?",
                    (digest(source_tokens["runner1"].strip()),)).fetchone(),
                "runner2": source_connection.execute(
                    "SELECT id,expires FROM runner_grants WHERE token_hash=?",
                    (digest(source_tokens["runner2"].strip()),)).fetchone(),
            }
        finally:
            source_connection.close()
        backup = self.cli("backup", self.source, "--output", str(self.archive))
        self.assertTrue(backup["ok"], backup)
        with tarfile.open(self.archive) as tar:
            names = {member.name for member in tar.getmembers()}
        joined = "\n".join(names)
        self.assertNotIn("manager.token", joined)
        self.assertNotIn("partner-1.token", joined)
        self.assertNotIn("partner-2.token", joined)
        self.assertNotIn("model-settings.json", joined)
        self.assertIn("profile/runner/partners/partner-1/runner.json", names)
        self.assertIn("profile/runner/partners/partner-2/runner.json", names)
        restored = self.cli("restore", None, "--archive", str(self.archive),
                            "--data-dir", str(self.target))
        self.assertTrue(restored["ok"], restored)
        audit = json.loads((self.target / "restore-audit.json").read_text())
        self.assertTrue(audit["reissued"]["managerGrant"])
        self.assertEqual(audit["reissued"]["runnerGrants"], 2)
        for name, relative in (
                ("manager", "runner/partners/manager.token"),
                ("runner1", "runner/partners/partner-1.token"),
                ("runner2", "runner/partners/partner-2.token")):
            token = (self.target / relative).read_text()
            self.assertNotEqual(token, source_tokens[name], f"{name} grant was reused")
            self.assertEqual((self.target / relative).stat().st_mode & 0o777, 0o600)
        model_settings = json.loads(
            (self.target / "runner" / "model-settings.json").read_text())
        self.assertEqual(model_settings["env"], {})
        self.assertEqual(model_settings["model"],
                         "tencent-cloud/deepseek-v4.1-flash-1017[1m]")
        config = json.loads((self.target / "config.json").read_text())
        project = config["real"]["projectId"]
        target_connection = sqlite3.connect(self.target / "data" / "preview.sqlite")
        try:
            target_manager = target_connection.execute(
                "SELECT id,expires,role FROM control_grants WHERE token_hash=?",
                (digest((self.target / "runner" / "partners" / "manager.token")
                        .read_text().strip()),)).fetchone()
            target_runner = target_connection.execute(
                "SELECT id,expires FROM runner_grants WHERE token_hash=?",
                (digest((self.target / "runner" / "partners" / "partner-1.token")
                        .read_text().strip()),)).fetchone()
        finally:
            target_connection.close()
        self.assertEqual(target_manager[1], source_grants["manager"][1],
                         "manager expiry was extended")
        self.assertEqual(target_runner[1], source_grants["runner1"][1],
                         "runner expiry was extended")
        self.assertNotEqual(target_manager[0], source_grants["manager"][0])
        self.assertNotEqual(target_runner[0], source_grants["runner1"][0])
        self.assertEqual(target_manager[2], "manager")
        self.assertEqual(config["real"]["partners"][0]["runnerGrantId"], target_runner[0])
        source_manager = source_tokens["manager"].strip()
        new_manager = (self.target / "runner" / "partners" / "manager.token").read_text().strip()
        source_runner = source_tokens["runner1"].strip()
        source_runner2 = source_tokens["runner2"].strip()
        new_runner = (self.target / "runner" / "partners" / "partner-1.token").read_text().strip()
        new_runner2 = (self.target / "runner" / "partners" / "partner-2.token").read_text().strip()

        self.cli("start", self.target, "--no-runner")
        self.started_target = True
        status = self.cli("status", self.target)
        self.assertTrue(status["ok"], status)
        base = f"http://127.0.0.1:{config['port']}"

        def manager_rooms(token):
            request = urllib.request.Request(
                f"{base}/selfhost/v1/projects/{project}/rooms",
                headers={"Authorization": "Bearer " + token})
            try:
                with urllib.request.urlopen(request, timeout=10) as response:
                    return response.status
            except urllib.error.HTTPError as error:
                return error.code

        def claim(token):
            request = urllib.request.Request(
                f"{base}/selfhost/v1/runner/claim", method="POST",
                data=json.dumps({"operationId": str(uuid.uuid4()),
                                 "executorId": "restore-check"}).encode(),
                headers={"Authorization": "Bearer " + token,
                         "Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(request, timeout=10) as response:
                    return response.status
            except urllib.error.HTTPError as error:
                return error.code

        self.assertEqual(manager_rooms(source_manager), 401)
        self.assertEqual(manager_rooms(new_manager), 200)
        self.assertEqual(claim(source_runner), 401)
        self.assertEqual(claim(new_runner), 200)
        self.assertEqual(claim(source_runner2), 401)
        self.assertEqual(claim(new_runner2), 200)
        self.cli("stop", self.target)
        self.started_target = False
        self.assertEqual(tree_hashes(self.source), source_hashes,
                         "real-mode backup/restore modified the source profile")
        self.assertTrue((self.source / "runner" / "partners" / "partner-1.token").is_file())
        self.evidence.append({
            "name": "real-credential-reissue",
            "result": "PASS",
            "managerRotated": True,
            "runnerRotated": True,
            "partnerCount": 2,
            "oldManagerRejected": True,
            "oldRunnerRejected": True,
            "newGrantsAccepted": True,
            "modelSettingsCredentialFree": True,
            "sourceUnchanged": True,
        })

    @classmethod
    def tearDownClass(cls):
        target = os.environ.get("CINDY_PREVIEW_BACKUP_EVIDENCE")
        if target and cls.evidence:
            path = Path(target)
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            path.write_text(json.dumps(cls.evidence, ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8")


if __name__ == "__main__":
    unittest.main(verbosity=2)
