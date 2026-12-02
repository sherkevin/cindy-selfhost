"""Offline package build, install, upgrade, rollback and recovery acceptance.

Only synthetic, operator-owned profiles under data3 are used.  No Docker pull,
real user data, 3018/3019 service, cloud model or Claude binary is touched.
"""
import hashlib
import http.cookiejar
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
import urllib.error
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "selfhost" / "chat"))
from store import Store  # noqa: E402
from supervisor import Supervisor  # noqa: E402
PACKAGE = ROOT / "selfhost" / "deploy" / "preview_package.py"
PYTHON = os.environ.get("CINDY_PREVIEW_PYTHON") or sys.executable
OFFICIAL = os.environ.get("AINDY_PREVIEW1_ARCHIVE")


def free_port():
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def sha256(path):
    hasher = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


class PreviewPackageTest(unittest.TestCase):
    evidence = []

    def setUp(self):
        parent = os.environ.get("CINDY_PREVIEW_BACKUP_TMP") or tempfile.gettempdir()
        self.folder = tempfile.TemporaryDirectory(prefix="cindy-package-", dir=parent)
        self.addCleanup(self.folder.cleanup)
        self.base = Path(self.folder.name)
        self.root = self.base / "package root"
        self.profile = self.base / "profile"
        self.port = free_port()
        self.ui_port = free_port()
        while self.ui_port == self.port:
            self.ui_port = free_port()
        self.env = {**os.environ, "CINDY_PREVIEW_PYTHON": PYTHON,
                    "TMPDIR": str(self.base), "CINDY_PREVIEW_BACKUP_TMP": str(self.base)}
        self.started = False

    def tearDown(self):
        if self.started:
            self.preview("stop", expect=(0, 3))
            self.started = False

    def package(self, *arguments, expect=0):
        process = subprocess.run([PYTHON, str(PACKAGE), *arguments, "--json"],
                                 capture_output=True, text=True, timeout=420, env=self.env)
        try:
            body = json.loads(process.stdout)
        except ValueError:
            body = None
        self.assertEqual(process.returncode, expect,
                         f"{arguments} exit {process.returncode}\n{process.stdout}\n{process.stderr}")
        return body

    def preview(self, command, *arguments, expect=(0,)):
        script = self.root / "current" / "selfhost" / "deploy" / "preview-release.py"
        process = subprocess.run(
            [PYTHON, str(script), command, "--data-dir", str(self.profile),
             *arguments, "--json"],
            capture_output=True, text=True, timeout=420, env=self.env)
        try:
            body = json.loads(process.stdout)
        except ValueError:
            body = None
        self.assertIn(process.returncode, expect,
                      f"{command} exit {process.returncode}\n{process.stdout}\n{process.stderr}")
        return process.returncode, body

    def build(self, version):
        archive = self.base / f"aindy-browser-preview-{version}.tar.gz"
        result = self.package("build", "--version", version, "--output", str(archive),
                              "--source", str(ROOT))
        self.assertTrue(result["ok"], result)
        return archive, result

    def init_profile(self):
        _, body = self.preview("init", "--name", "Synthetic package owner",
                               "--port", str(self.port), "--ui-port", str(self.ui_port))
        self.assertTrue(body["ok"], body)
        _, body = self.preview("start")
        self.started = True
        self.assertTrue(body["ok"], body)
        _, smoke = self.preview("smoke")
        self.assertTrue(smoke["ok"], smoke)
        return smoke

    def ui_groups(self):
        config = json.loads((self.profile / "config.json").read_text())
        base = f"http://127.0.0.1:{config['uiPort']}"
        code = (self.profile / "ui-code").read_text().strip()
        jar = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        request = urllib.request.Request(
            base + "/api/login", data=json.dumps({"code": code}).encode(),
            headers={"Content-Type": "application/json", "Origin": base}, method="POST")
        with opener.open(request, timeout=15) as response:
            self.assertEqual(response.status, 200)
        request = urllib.request.Request(
            base + "/api/rpc", data=json.dumps({"action": "groups", "args": []}).encode(),
            headers={"Content-Type": "application/json", "Origin": base}, method="POST")
        with opener.open(request, timeout=15) as response:
            groups = json.loads(response.read().decode())["groups"]
        with opener.open(urllib.request.Request(base + "/"), timeout=15) as response:
            page = response.read().decode("utf-8", "replace")
        self.assertIn("<!doctype html", page.lower())
        return groups

    def database_counts(self):
        connection = sqlite3.connect(self.profile / "data" / "preview.sqlite")
        try:
            return {
                "messages": connection.execute("SELECT count(*) FROM messages").fetchone()[0],
                "completed": connection.execute(
                    "SELECT count(*) FROM group_work WHERE status='completed'").fetchone()[0],
                "rooms": connection.execute("SELECT count(*) FROM rooms").fetchone()[0],
                "projects": connection.execute(
                    "SELECT count(*) FROM control_projects").fetchone()[0],
            }
        finally:
            connection.close()

    def test_package_install_upgrade_rollback_recovery(self):
        first_archive, first = self.build("0.1.0-preview.1")
        # G1: two builds from the same source are byte-for-byte reproducible.
        second_archive = self.base / "repeat.tar.gz"
        second = self.package("build", "--version", "0.1.0-preview.1",
                              "--output", str(second_archive), "--source", str(ROOT))
        self.assertEqual(sha256(first_archive), sha256(second_archive))
        self.assertEqual(first["sha256"], second["sha256"])
        verified = self.package("verify", "--archive", str(first_archive))
        self.assertTrue(verified["ok"], verified)
        self.assertLess(first["bytes"], 5 * 1024 * 1024)
        with __import__("tarfile").open(first_archive) as tar:
            names = [member.name for member in tar.getmembers()]
        joined = "\n".join(names)
        for required in (
                "/LICENSE", "/NOTICE", "/selfhost/UPSTREAM.json",
                "/selfhost/upstream/cindy-protocol/LICENSE",
                "/apps/host/src/selfhost-web-groups.mjs",
                "/apps/host/src/selfhost-web-inbox.mjs",
                "/selfhost/chat/worktree.py",
                "/selfhost/models/usage_ledger.py",
                "/selfhost/models/usage_ledger_cli.py",
                "/selfhost/device/file-transfer.mjs",
                "/selfhost/device/file-cli.mjs"):
            self.assertIn(required, joined)
        for forbidden in ("__pycache__", "node_modules/", "/profile/",
                          "account.json", "preview.sqlite", ".token", "/bin/claude"):
            self.assertNotIn(forbidden, joined)
        self.assertFalse(first["manifest"]["runtime"]["originalWebBundled"])

        installed = self.package("install", "--archive", str(first_archive),
                                 "--root", str(self.root))
        self.assertTrue(installed["ok"], installed)
        self.assertEqual(installed["version"], "0.1.0-preview.1")
        self.assertTrue((self.root / "current" / "selfhost" / "deploy" /
                         "preview-release.py").is_file())
        status = self.package("status", "--root", str(self.root))
        self.assertEqual(status["current"], "0.1.0-preview.1")
        # Repeated install must verify actual installed bytes, not just the manifest.
        ui = self.root / "current" / "selfhost" / "deploy" / "preview-ui.html"
        ui_bytes = ui.read_bytes()
        ui.unlink()
        repaired = self.package("install", "--archive", str(first_archive),
                                "--root", str(self.root))
        self.assertTrue(repaired["ok"], repaired)
        self.assertTrue(repaired["repaired"], repaired)
        self.assertFalse(repaired["alreadyInstalled"], repaired)
        self.assertEqual(ui.read_bytes(), ui_bytes)
        # The installed runtime modules are actually callable from the package,
        # not merely present in the manifest.
        ledger = self.base / "usage.sqlite"
        usage = self.root / "current" / "selfhost" / "models" / "usage_ledger_cli.py"
        receipt = self.root / "current" / "selfhost" / "models" / "usage-receipt.example.json"
        prices = self.root / "current" / "selfhost" / "models" / "prices.example.json"
        for arguments in (
                ["import", "--ledger", str(ledger), "--receipt", str(receipt),
                 "--price", str(prices)],
                ["list", "--ledger", str(ledger)]):
            process = subprocess.run([PYTHON, str(usage), *arguments],
                                     capture_output=True, text=True, timeout=60, env=self.env)
            self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
            self.assertTrue(json.loads(process.stdout)["ok"])
        worktree = self.root / "current" / "selfhost" / "chat" / "worktree.py"
        worktree_help = subprocess.run([PYTHON, str(worktree), "--help"],
                                       capture_output=True, text=True, timeout=60, env=self.env)
        self.assertEqual(worktree_help.returncode, 0, worktree_help.stdout + worktree_help.stderr)
        node = shutil.which("node")
        self.assertTrue(node)
        file_cli = self.root / "current" / "selfhost" / "device" / "file-cli.mjs"
        node_check = subprocess.run([node, "--check", str(file_cli)],
                                    capture_output=True, text=True, timeout=60)
        self.assertEqual(node_check.returncode, 0, node_check.stderr)
        inbox = self.root / "current" / "apps" / "host" / "src" / "selfhost-web-inbox.mjs"
        inbox_check = subprocess.run(
            [node, "--input-type=module", "-e",
             "import(" + json.dumps(inbox.as_uri()) + ").then(m => {"
             "if (typeof m.parseTaskId !== 'function') process.exit(3);})"],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(inbox_check.returncode, 0, inbox_check.stderr)
        ui.write_bytes(b"local edit must not be overwritten")
        edited = self.package("install", "--archive", str(first_archive),
                              "--root", str(self.root), expect=2)
        self.assertFalse(edited["ok"])
        self.assertEqual(ui.read_bytes(), b"local edit must not be overwritten")
        ui.write_bytes(ui_bytes)
        smoke = self.init_profile()
        self.assertTrue(smoke["ok"], smoke)
        store = Store(self.profile / "data" / "preview.sqlite")
        try:
            project = Supervisor(store).create_project(
                smoke["actorId"], "Synthetic package project", [smoke["botActorId"]])
        finally:
            store.db.close()
        self.assertTrue(project["projectId"])
        counts_before = self.database_counts()
        self.assertEqual(counts_before["projects"], 1)
        self.assertGreaterEqual(counts_before["messages"], 2)
        self.assertGreaterEqual(counts_before["completed"], 1)
        groups = self.ui_groups()
        self.assertTrue(any("Preview smoke" in group.get("name", "") for group in groups), groups)
        account_token = json.loads((self.profile / "account.json").read_text())["token"]
        self.preview("stop")
        self.started = False

        # G2: build and upgrade to a second synthetic version; data/account stays.
        second_version, _ = self.build("0.1.0-preview.2")
        upgraded = self.package("upgrade", "--root", str(self.root),
                                "--archive", str(second_version), "--profile", str(self.profile))
        self.assertTrue(upgraded["ok"], upgraded)
        self.assertEqual(upgraded["version"], "0.1.0-preview.2")
        self.assertEqual(upgraded["previous"], "0.1.0-preview.1")
        self.assertTrue(Path(upgraded["backup"]).is_file())
        self.assertEqual(self.package("status", "--root", str(self.root))["previous"],
                         "0.1.0-preview.1")
        repeat = self.package("upgrade", "--root", str(self.root),
                              "--archive", str(second_version), "--profile", str(self.profile))
        self.assertTrue(repeat["alreadyInstalled"], repeat)
        _, body = self.preview("start")
        self.started = True
        self.assertTrue(body["ok"], body)
        _, check = self.preview("smoke", "--check")
        self.assertTrue(check["ok"], check)
        self.assertTrue(check["messagesPresent"], check)
        self.assertEqual(len(self.ui_groups()), len(groups))
        base = f"http://127.0.0.1:{json.loads((self.profile / 'config.json').read_text())['port']}"
        request = urllib.request.Request(base + "/v1/me",
                                         headers={"Authorization": "Bearer " + account_token})
        with urllib.request.urlopen(request, timeout=10) as response:
            self.assertEqual(response.status, 200)
        # Same-version upgrade also verifies/repairs actual installed bytes.
        same_ui = self.root / "current" / "selfhost" / "deploy" / "preview-ui.html"
        same_ui_bytes = same_ui.read_bytes()
        same_ui.unlink()
        same_repaired = self.package("upgrade", "--root", str(self.root),
                                     "--archive", str(second_version),
                                     "--profile", str(self.profile))
        self.assertTrue(same_repaired["repaired"], same_repaired)
        self.assertEqual(same_ui.read_bytes(), same_ui_bytes)

        # A running instance is never force-upgraded.
        _, body = self.preview("start")
        self.started = True
        third_version, _ = self.build("0.1.0-preview.3")
        running_refused = self.package("upgrade", "--root", str(self.root),
                                       "--archive", str(third_version),
                                       "--profile", str(self.profile), expect=2)
        self.assertIn("仍在运行", running_refused["error"])
        _, body = self.preview("stop")
        self.started = False

        # Upgrade source must also have intact bytes; a missing UI entry is not
        # silently treated as a working version.
        current_ui = self.root / "current" / "selfhost" / "deploy" / "preview-ui.html"
        current_ui_bytes = current_ui.read_bytes()
        current_ui.unlink()
        source_refused = self.package("upgrade", "--root", str(self.root),
                                      "--archive", str(third_version),
                                      "--profile", str(self.profile), expect=2)
        self.assertIn("缺少必要文件", source_refused["error"])
        unhealthy = self.package("status", "--root", str(self.root), expect=2)
        self.assertFalse(unhealthy["ok"])
        self.assertFalse(unhealthy["installedFilesValid"])
        self.assertEqual(unhealthy["current"], "0.1.0-preview.2")
        current_ui.write_bytes(current_ui_bytes)

        # G3: in-flight work produces a recoverable backup and never switches.
        connection = sqlite3.connect(self.profile / "data" / "preview.sqlite")
        try:
            row = connection.execute(
                "SELECT room,bot,source,requested_by FROM group_work LIMIT 1").fetchone()
            connection.execute(
                "INSERT INTO group_work(id,room,bot,source,requested_by,lane,seq,depth,status,"
                "created,updated,plan,plan_step,round,circle) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (str(uuid.uuid4()), *row, "in-flight", 1, 0, "queued",
                 "2026-12-02T00:00:00+00:00", "2026-12-02T00:00:00+00:00", "", -1, "", 0))
            connection.commit()
        finally:
            connection.close()
        refused = self.package("upgrade", "--root", str(self.root),
                               "--archive", str(third_version), "--profile", str(self.profile),
                               expect=2)
        self.assertIn("在途任务", refused["error"])
        self.assertTrue(Path(refused["error"].split("：", 1)[-1].split("。", 1)[0]).is_file())
        self.assertEqual(self.package("status", "--root", str(self.root))["current"],
                         "0.1.0-preview.2")
        connection = sqlite3.connect(self.profile / "data" / "preview.sqlite")
        try:
            connection.execute("UPDATE group_work SET status='cancelled' WHERE status='queued'")
            connection.commit()
        finally:
            connection.close()
        upgraded = self.package("upgrade", "--root", str(self.root),
                                "--archive", str(third_version), "--profile", str(self.profile))
        self.assertTrue(upgraded["ok"], upgraded)
        self.assertEqual(upgraded["version"], "0.1.0-preview.3")

        # Corrupt input is rejected without touching current/profile.
        corrupt = self.base / "corrupt.tar.gz"
        corrupt.write_bytes(third_version.read_bytes()[:third_version.stat().st_size // 2])
        before = self.database_counts()
        rejected = self.package("upgrade", "--root", str(self.root),
                                "--archive", str(corrupt), "--profile", str(self.profile),
                                expect=2)
        self.assertFalse(rejected["ok"])
        self.assertEqual(self.package("status", "--root", str(self.root))["current"],
                         "0.1.0-preview.3")
        self.assertEqual(self.database_counts(), before)

        # A version-directory obstruction is a mid-install failure; retry works.
        obstruction = self.root / "releases" / "0.1.0-preview.4"
        obstruction.write_text("not a release", encoding="utf-8")
        fourth_version, _ = self.build("0.1.0-preview.4")
        failed = self.package("upgrade", "--root", str(self.root),
                              "--archive", str(fourth_version), "--profile", str(self.profile),
                              expect=2)
        self.assertFalse(failed["ok"])
        self.assertEqual(self.package("status", "--root", str(self.root))["current"],
                         "0.1.0-preview.3")
        obstruction.unlink()
        retried = self.package("upgrade", "--root", str(self.root),
                               "--archive", str(fourth_version), "--profile", str(self.profile))
        self.assertTrue(retried["ok"], retried)
        self.assertEqual(retried["version"], "0.1.0-preview.4")

        # G3: rollback verifies the target release bytes before switching.
        target_ui = (self.root / "releases" / "0.1.0-preview.3" / "selfhost" /
                     "deploy" / "preview-ui.html")
        target_ui_bytes = target_ui.read_bytes()
        target_ui.unlink()
        refused_target = self.package("rollback", "--root", str(self.root),
                                      "--profile", str(self.profile),
                                      "--to", "0.1.0-preview.3", expect=2)
        self.assertFalse(refused_target["ok"])
        self.assertEqual(self.package("status", "--root", str(self.root))["current"],
                         "0.1.0-preview.4")
        target_ui.write_bytes(target_ui_bytes)
        # G3: rollback to the previous version and read the original group/messages.
        rolled = self.package("rollback", "--root", str(self.root),
                              "--profile", str(self.profile), "--to", "0.1.0-preview.3")
        self.assertTrue(rolled["ok"], rolled)
        self.assertEqual(rolled["version"], "0.1.0-preview.3")
        self.preview("start")[1]
        self.started = True
        _, check = self.preview("smoke", "--check")
        self.assertTrue(check["ok"], check)
        self.assertTrue(check["messagesPresent"], check)
        self.assertEqual(self.database_counts()["completed"], counts_before["completed"])
        self.assertGreaterEqual(len(self.ui_groups()), 1)
        self.preview("stop")
        self.started = False

        # Incompatible profile format refuses rollback and leaves data/version intact.
        config_path = self.profile / "config.json"
        original_config = config_path.read_text()
        config = json.loads(original_config)
        config["schemaVersion"] = 99
        config_path.write_text(json.dumps(config), encoding="utf-8")
        incompatible = self.package("rollback", "--root", str(self.root),
                                    "--profile", str(self.profile),
                                    "--to", "0.1.0-preview.2", expect=2)
        self.assertIn("数据格式", incompatible["error"])
        self.assertEqual(self.package("status", "--root", str(self.root))["current"],
                         "0.1.0-preview.3")
        config_path.write_text(original_config, encoding="utf-8")

        # Existing backup + restore + start path preserves the synthetic room.
        backup_archive = self.base / "recovery-backup.tar.gz"
        _, backup = self.preview("backup", "--output", str(backup_archive))
        self.assertTrue(backup["ok"], backup)
        restored = self.base / "restored profile"
        process = subprocess.run(
            [PYTHON, str(self.root / "current" / "selfhost" / "deploy" / "preview-release.py"),
             "restore", "--archive", str(backup_archive), "--data-dir", str(restored), "--json"],
            capture_output=True, text=True, timeout=300, env=self.env)
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        restored_body = json.loads(process.stdout)
        self.assertTrue(restored_body["ok"], restored_body)
        self.assertEqual(restored_body["counts"]["messages"], counts_before["messages"])
        process = subprocess.run(
            [PYTHON, str(self.root / "current" / "selfhost" / "deploy" / "preview-release.py"),
             "start", "--data-dir", str(restored), "--json"],
            capture_output=True, text=True, timeout=300, env=self.env)
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        started = json.loads(process.stdout)
        self.assertTrue(started["ok"], started)
        process = subprocess.run(
            [PYTHON, str(self.root / "current" / "selfhost" / "deploy" / "preview-release.py"),
             "smoke", "--data-dir", str(restored), "--check", "--json"],
            capture_output=True, text=True, timeout=300, env=self.env)
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        self.assertTrue(json.loads(process.stdout)["messagesPresent"])
        subprocess.run(
            [PYTHON, str(self.root / "current" / "selfhost" / "deploy" / "preview-release.py"),
             "stop", "--data-dir", str(restored), "--json"],
            capture_output=True, text=True, timeout=120, env=self.env)
        document = (ROOT / "selfhost" / "docs" / "PREVIEW-PACKAGE.zh-CN.md").read_text()
        for heading in ("构建可核对的小包", "安装并启动隔离的后备浏览器", "原地升级", "回退",
                        "许可证与来源", "安全边界"):
            self.assertIn(heading, document)
        self.evidence.append({
            "name": "offline-package-journey",
            "result": "PASS",
            "packageSha256": first["sha256"],
            "reproducible": True,
            "archiveBytes": first["bytes"],
            "installed": "0.1.0-preview.1",
            "upgraded": "0.1.0-preview.4",
            "rolledBack": "0.1.0-preview.3",
            "counts": counts_before,
            "activeTaskRefused": True,
            "corruptRefused": True,
            "midInstallRetry": True,
            "incompatibleFormatRefused": True,
            "fallbackUiGroups": len(groups),
            "backupRestoreStarted": True,
            "originalWebBundled": False,
            "missingUiRepaired": True,
            "localEditRefused": True,
            "rollbackTargetVerified": True,
            "upgradeSourceVerified": True,
            "sameVersionRepair": True,
            "usageLedgerCallable": True,
            "worktreeHelpCallable": True,
            "deviceFileCliSyntax": True,
            "webInboxImportable": True,
        })

    def test_build_rejects_missing_required_runtime(self):
        source = self.base / "build source"
        source.mkdir()
        archive = self.base / "head.tar"
        subprocess.run(["git", "-C", str(ROOT), "archive", "--format=tar",
                        "--output", str(archive), "HEAD"], check=True,
                       capture_output=True, text=True, timeout=120)
        with tarfile.open(archive) as tar:
            tar.extractall(source, filter="data")
        package_source = source
        missing = package_source / "selfhost" / "device" / "file-cli.mjs"
        missing.unlink()
        result = self.package("build", "--version", "0.1.0-preview.2",
                              "--output", str(self.base / "must-fail.tar.gz"),
                              "--source", str(package_source), expect=2)
        self.assertFalse(result["ok"])
        self.assertIn("selfhost/device/file-cli.mjs", result["error"])
        good = self.base / "good-for-archive.tar.gz"
        built = self.package("build", "--version", "0.1.0-preview.2",
                             "--output", str(good), "--source", str(ROOT))
        self.assertTrue(built["ok"], built)
        broken = self.base / "missing-member.tar.gz"
        with tarfile.open(good, "r:gz") as source_tar, tarfile.open(broken, "w:gz") as target_tar:
            for member in source_tar.getmembers():
                if member.name.endswith("/selfhost/device/file-cli.mjs"):
                    continue
                stream = source_tar.extractfile(member)
                target_tar.addfile(member, io.BytesIO(stream.read()) if stream else None)
        missing_member = self.package("verify", "--archive", str(broken), expect=2)
        self.assertFalse(missing_member["ok"])
        self.evidence.append({
            "name": "missing-required-build-and-archive-rejected",
            "result": "PASS",
            "missing": "selfhost/device/file-cli.mjs",
        })

    def test_official_preview1_archive_migration(self):
        if not OFFICIAL:
            self.skipTest("Set AINDY_PREVIEW1_ARCHIVE to run the original preview.1 migration")
        official = Path(OFFICIAL)
        self.assertTrue(official.is_file(), f"Missing preview.1 archive: {official}")
        official_sha = sha256(official)
        self.assertEqual(
            official_sha,
            "16a75684bd2d87c1bae74c19b77d827a90111ce6f12523c42ae208a09dd424d6")
        source = self.base / "official source"
        source.mkdir()
        with tarfile.open(official, "r:gz") as archive:
            archive.extractall(source, filter="data")
        package_source = source / "aindy-browser-preview-0.1.0-preview.1"
        self.assertTrue((package_source / "selfhost/deploy/preview-release.py").is_file())
        legacy, _ = self.build_from(package_source, "0.1.0-preview.1+legacy", legacy=True)
        installed = self.package("install", "--archive", str(legacy),
                                 "--root", str(self.root))
        self.assertTrue(installed["ok"], installed)
        smoke = self.init_profile()
        self.assertTrue(smoke["ok"], smoke)
        counts = self.database_counts()
        self.assertGreaterEqual(counts["messages"], 2)
        self.assertGreaterEqual(counts["completed"], 1)
        self.preview("stop")
        self.started = False
        current, _ = self.build("0.1.0-preview.2")
        upgraded = self.package("upgrade", "--root", str(self.root),
                                "--archive", str(current), "--profile", str(self.profile))
        self.assertTrue(upgraded["ok"], upgraded)
        self.preview("start")
        self.started = True
        _, check = self.preview("smoke", "--check")
        self.assertTrue(check["ok"], check)
        self.preview("stop")
        self.started = False
        rolled = self.package("rollback", "--root", str(self.root),
                              "--profile", str(self.profile),
                              "--to", "0.1.0-preview.1+legacy")
        self.assertTrue(rolled["ok"], rolled)
        self.preview("start")
        self.started = True
        _, check = self.preview("smoke", "--check")
        self.assertTrue(check["ok"], check)
        self.assertTrue(check["messagesPresent"], check)
        self.preview("stop")
        self.started = False
        adopted = self.base / "adopted official profile"
        adopted_result = self.package("adopt-profile",
                                      "--source-profile", str(self.profile),
                                      "--data-dir", str(adopted))
        self.assertTrue(adopted_result["ok"], adopted_result)
        adopted_config = json.loads((adopted / "config.json").read_text())
        self.assertEqual(Path(adopted_config["database"]), adopted / "data" / "preview.sqlite")
        original_account = json.loads((self.profile / "account.json").read_text())
        adopted_account = json.loads((adopted / "account.json").read_text())
        self.assertEqual(adopted_account["actorId"], original_account["actorId"])
        self.assertTrue((adopted / "data" / "preview.sqlite").is_file())
        self.evidence.append({
            "name": "official-preview1-migration",
            "result": "PASS",
            "officialArchiveSha256": official_sha,
            "legacyVersion": "0.1.0-preview.1+legacy",
            "upgradedTo": "0.1.0-preview.2",
            "rolledBackToLegacy": True,
            "profileOnlyAdoption": bool(adopted_result),
            "counts": counts,
        })

    def build_from(self, source, version, legacy=False):
        archive = self.base / f"aindy-browser-preview-{version}.tar.gz"
        arguments = ["build", "--version", version, "--output", str(archive),
                     "--source", str(source)]
        if legacy:
            arguments.append("--legacy")
        result = self.package(*arguments)
        self.assertTrue(result["ok"], result)
        return archive, result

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
