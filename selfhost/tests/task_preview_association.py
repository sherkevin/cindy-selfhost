#!/usr/bin/env python3
"""Operator association lifecycle: concurrency, retries, revocation and migration.

Uses one synthetic preview profile and the normal operator entry. No browser, model,
network or launcher process is involved: no runner is started, so results are
restart-required and no paid model call can occur.

Covers:
  * successful link and idempotent duplicate (same grant/index, one active grant);
  * two partners linked concurrently (distinct indices/grants, no lost link);
  * a pre-commit write failure compensates only this partner's grant/files;
  * a lost link write retried without doubling the grant;
  * revocation then explicit re-authorization;
  * a turn-8 link migrated via the token hash without a new grant;
  * an unverifiable legacy config refused without --reconfirm and repaired with it.
"""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import uuid
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from task_preview_launcher import (  # noqa: E402
    BACKEND, CLAUDE, LAUNCHER, PREVIEW_LAUNCHER, PYTHON, ROOT, TMP, base_env, free_port, run,
)


def load_launcher():
    spec = importlib.util.spec_from_file_location("original_web_assoc", LAUNCHER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class AssociationLifecycleTest(unittest.TestCase):
    def setUp(self):
        missing = [label for label, ok in (
            ("launcher", LAUNCHER.is_file()), ("preview CLI", PREVIEW_LAUNCHER.is_file()),
            ("backend", (BACKEND / "selfhost/chat/store.py").is_file()),
            ("native Claude", Path(CLAUDE).is_file())) if not ok]
        if missing:
            self.skipTest("association prerequisites missing: " + ", ".join(missing))
        TMP.mkdir(parents=True, exist_ok=True)
        self.folder = tempfile.TemporaryDirectory(prefix="task-preview-assoc-", dir=str(TMP))
        self.addCleanup(self.folder.cleanup)
        self.profile = Path(self.folder.name) / "profile"
        chat_port, ui_port = free_port(), free_port()
        while ui_port == chat_port:
            ui_port = free_port()
        created = run([PYTHON, str(PREVIEW_LAUNCHER), "init", "--data-dir", str(self.profile),
                       "--name", "Assoc owner", "--port", str(chat_port),
                       "--ui-port", str(ui_port), "--real", "--claude", CLAUDE,
                       "--partner", "Provisioned partner", "--project-name", "Assoc project",
                       "--json"], env=base_env(), timeout=180)
        self.assertEqual(created.returncode, 0, created.stdout + created.stderr)
        self.config = json.loads((self.profile / "config.json").read_text(encoding="utf-8"))
        self.account = json.loads((self.profile / "account.json").read_text(encoding="utf-8"))
        sys.path.insert(0, str(BACKEND / "selfhost/chat"))
        from store import Store  # noqa: PLC0415
        self.Store = Store
        self.store = Store(Path(self.config["database"]))
        self.module = load_launcher()
        self.evidence = {"schemaVersion": 1}

    def tearDown(self):
        try:
            self.store.db.close()
        except Exception:
            pass

    def create_bot(self, name):
        return self.store.register_bot(self.account["actorId"], {
            "kind": "bot", "externalId": "assoc-" + uuid.uuid4().hex, "name": name,
        })

    def command(self, actor, *extra):
        return [PYTHON, str(LAUNCHER), "link-partner", "--profile", str(self.profile),
                "--partner-actor", actor, "--repo", str(ROOT), "--backend-repo", str(BACKEND),
                "--json", *extra]

    def link(self, actor, *extra):
        return run(self.command(actor, *extra), env=base_env(), timeout=120)

    def inner_args(self, actor, reconfirm=False):
        return argparse.Namespace(profile=str(self.profile), partner_actor=actor, name=None,
                                  reconfirm=reconfirm, repo=str(ROOT),
                                  backend_repo=str(BACKEND), json=True)

    def grants(self, actor):
        return self.store.db.execute(
            "SELECT id, token_hash IS NOT NULL FROM runner_grants WHERE project=? AND bot=?",
            (self.config["real"]["projectId"], actor)).fetchall()

    def active(self, actor):
        return [row[0] for row in self.grants(actor) if row[1]]

    def link_row(self, actor):
        data = json.loads((self.profile / "original-web" / "partner-links.json").read_text())
        return next((row for row in data["links"] if row["actorId"] == actor), None)

    def partners(self):
        real = json.loads((self.profile / "config.json").read_text())["real"]
        return real["partners"]

    def test_live_runner_reloads_rotated_grant(self):
        actor = self.create_bot("Renewed partner")["id"]
        linked = json.loads(self.link(actor).stdout)
        partner = next(item for item in self.partners() if item["partnerId"] == actor)
        state_dir = self.profile / "original-web"
        # Each synthetic worker reads its token once, as preview_agent.py does.
        def start_probe(cmd, **_kwargs):
            probe = ("import hashlib,sys,time;from pathlib import Path;"
                     "token=Path(sys.argv[sys.argv.index('--token-file')+1]).read_text().strip();"
                     "Path(sys.argv[1]).write_text(hashlib.sha256(token.encode()).hexdigest());"
                     "time.sleep(60)")
            child = subprocess.Popen([sys.executable, "-c", probe, str(state_dir / "probe.sha256"), *cmd[2:]])
            self.addCleanup(child.wait)
            self.addCleanup(child.terminate)
            return child

        old = start_probe(["python", "runner", "--config", partner["runnerConfig"],
                           "--token-file", partner["tokenFile"]])
        runner = {"pid": old.pid, "startTime": self.module.process_start_time(old.pid),
                  "label": f"runner-{linked['runnerIndex']}", "partnerId": actor,
                  "grantId": linked["grantId"], "runnerIndex": linked["runnerIndex"],
                  "model": linked["model"], "configPath": partner["runnerConfig"]}
        host = {"pid": os.getpid(), "startTime": self.module.process_start_time(os.getpid()), "label": "host"}
        recorded = state_dir / "state.json"
        self.module.write_json(recorded, {"processes": [host, runner]})
        self.store.db.execute("UPDATE runner_grants SET token_hash=NULL WHERE id=?", (linked["grantId"],))
        with patch.object(self.module, "spawn_detached", side_effect=start_probe), \
             patch.object(self.module, "model_env", return_value=({}, None)), \
             patch.object(self.module, "emit") as emit:
            self.module.command_link_partner(self.inner_args(actor))
        renewal = emit.call_args.args[0]
        self.assertEqual(renewal["runnerState"], "runnable")
        self.assertNotEqual(renewal["runnerPid"], old.pid)
        self.assertIsNotNone(old.poll())
        row = self.store.db.execute("SELECT token_hash FROM runner_grants WHERE id=?",
                                    (renewal["grantId"],)).fetchone()
        self.assertEqual((state_dir / "probe.sha256").read_text(), row[0])
        records = json.loads(recorded.read_text())["processes"]
        self.assertEqual(len(records), 2)
        status = json.loads(self.module.runner_status_path(self.profile).read_text())["runners"][actor]
        self.assertEqual((status["pid"], status["grantId"]), (renewal["runnerPid"], renewal["grantId"]))

    def test_link_concurrency_recovery_revocation_and_migration(self):
        a = self.create_bot("Assoc A")
        result = self.link(a["id"])
        self.assertEqual(result.returncode, 0, result.stderr)
        first = json.loads(result.stdout)
        self.assertTrue(first["linked"])
        self.assertTrue(first["grantId"])
        self.assertEqual(len(self.active(a["id"])), 1)
        self.assertTrue(Path(first["configPath"]).is_file())
        self.assertTrue((self.profile / "runner" / "partners" /
                         f"partner-{first['runnerIndex']}.token").is_file())
        row = self.link_row(a["id"])
        self.assertEqual(row["grantId"], first["grantId"])
        self.assertEqual(row["ownerAccountId"], self.account["actorId"])
        self.assertEqual(row["projectId"], self.config["real"]["projectId"])
        self.assertEqual(row["configPath"], first["configPath"])
        self.evidence["success"] = {"index": first["runnerIndex"], "grantId": first["grantId"]}

        duplicate = self.link(a["id"])
        self.assertEqual(duplicate.returncode, 0, duplicate.stderr)
        again = json.loads(duplicate.stdout)
        self.assertEqual(again["grantId"], first["grantId"])
        self.assertEqual(again["runnerIndex"], first["runnerIndex"])
        self.assertEqual(len(self.active(a["id"])), 1)
        self.evidence["duplicate"] = {"sameGrant": True, "activeGrants": 1}

        # The same lifecycle lock used by start/stop/add-partner blocks a concurrent link.
        with self.module.lifecycle_lock(self.profile):
            blocked = run(self.command(a["id"]),
                          env={**base_env(), "CINDY_ORIGINAL_WEB_LOCK_TIMEOUT": "0.3"},
                          timeout=30)
        self.assertNotEqual(blocked.returncode, 0)
        self.assertIn("正在进行", blocked.stderr)
        self.evidence["lockContention"] = {"refusedWhileHeld": True}

        c = self.create_bot("Assoc C")
        processes = [subprocess.Popen(self.command(a["id"]), cwd=str(ROOT), env=base_env(),
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True),
                     subprocess.Popen(self.command(c["id"]), cwd=str(ROOT), env=base_env(),
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)]
        outputs = [process.communicate(timeout=180) for process in processes]
        codes = [process.returncode for process in processes]
        self.assertEqual(codes, [0, 0], outputs)
        second = json.loads(outputs[1][0])
        self.assertNotEqual(second["runnerIndex"], first["runnerIndex"])
        self.assertNotEqual(second["grantId"], first["grantId"])
        self.assertEqual(len(self.active(a["id"])), 1)
        self.assertEqual(len(self.active(c["id"])), 1)
        self.assertIsNotNone(self.link_row(c["id"]))
        self.evidence["parallel"] = {"indices": [first["runnerIndex"], second["runnerIndex"]],
                                     "distinctGrants": True}

        # Pre-commit failure: only this partner's new grant/files are rolled back.
        d = self.create_bot("Assoc partial")
        original_write_links = self.module.write_links

        def fail_links(*_args, **_kwargs):
            raise OSError("synthetic link write failure")

        self.module.write_links = fail_links
        try:
            with self.assertRaises(Exception):
                self.module._command_link_partner_locked(self.inner_args(d["id"]))
        finally:
            self.module.write_links = original_write_links
        self.assertEqual(self.active(d["id"]), [])
        self.assertFalse(any(item["partnerId"] == d["id"] for item in self.partners()))
        self.assertIsNone(self.link_row(d["id"]))
        retry = self.link(d["id"])
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertEqual(len(self.active(d["id"])), 1)
        self.evidence["partialRollback"] = {"grantRevoked": True, "retryActiveGrants": 1}

        # Lost link write (crash before publish): retry reuses the exact active grant.
        e = self.create_bot("Assoc crash")
        self.module.write_links = lambda *_args, **_kwargs: None
        try:
            self.module._command_link_partner_locked(self.inner_args(e["id"]))
        finally:
            self.module.write_links = original_write_links
        self.assertIsNone(self.link_row(e["id"]))
        grant_before = self.active(e["id"])
        self.assertEqual(len(grant_before), 1)
        retried = self.link(e["id"])
        self.assertEqual(retried.returncode, 0, retried.stderr)
        grant_after = self.active(e["id"])
        self.assertEqual(grant_after, grant_before)
        self.assertEqual(self.link_row(e["id"])["grantId"], grant_before[0])
        self.evidence["lostWriteRetry"] = {"sameGrant": True, "activeGrants": 1}

        # Revocation is visible in the grant record; an explicit link issues exactly one new grant.
        self.store.db.execute("UPDATE runner_grants SET token_hash=NULL WHERE id=?", (first["grantId"],))
        reauthorized = self.link(a["id"])
        self.assertEqual(reauthorized.returncode, 0, reauthorized.stderr)
        renewed = json.loads(reauthorized.stdout)
        self.assertTrue(renewed["reauthorized"])
        self.assertNotEqual(renewed["grantId"], first["grantId"])
        self.assertEqual(len(self.active(a["id"])), 1)
        self.assertEqual(self.link_row(a["id"])["grantId"], renewed["grantId"])
        self.evidence["revocation"] = {"newGrant": True, "activeGrants": 1}

        # Turn-8 migration: no grant id in the link, matching token hash -> same grant.
        links_path = self.profile / "original-web" / "partner-links.json"
        data = json.loads(links_path.read_text())
        target = next(row for row in data["links"] if row["actorId"] == c["id"])
        old_grant = target["grantId"]
        target.pop("grantId", None)
        target.pop("configPath", None)
        links_path.write_text(json.dumps(data, ensure_ascii=False, indent=2))
        migrated = self.link(c["id"])
        self.assertEqual(migrated.returncode, 0, migrated.stderr)
        self.assertEqual(self.active(c["id"]), [old_grant])
        self.assertEqual(self.link_row(c["id"])["grantId"], old_grant)
        self.evidence["migration"] = {"sameGrant": True}

        # Unverifiable legacy config: refuse without --reconfirm, repair with it.
        f = self.create_bot("Assoc legacy")
        linked_f = self.link(f["id"])
        self.assertEqual(linked_f.returncode, 0, linked_f.stderr)
        f_grant = json.loads(linked_f.stdout)["grantId"]
        partner_f = next(item for item in self.partners() if item["partnerId"] == f["id"])
        Path(partner_f["tokenFile"]).write_text("rnr_synthetic_wrong_token\n", encoding="utf-8")
        # Even a current link ID cannot verify a mismatched token. A failed replacement
        # must preserve grants that were active when the operator requested reconfirmation.
        self.assertNotEqual(self.link(f["id"]).returncode, 0)
        with patch.object(self.module, "write_links", side_effect=OSError("link write failed")):
            with self.assertRaises(self.module.LauncherError):
                self.module._command_link_partner_locked(self.inner_args(f["id"], reconfirm=True))
        self.assertEqual(self.active(f["id"]), [f_grant])
        self.assertEqual(self.link_row(f["id"])["grantId"], f_grant)
        self.assertEqual(Path(partner_f["tokenFile"]).read_text(), "rnr_synthetic_wrong_token\n")
        data = json.loads(links_path.read_text())
        target = next(row for row in data["links"] if row["actorId"] == f["id"])
        target.pop("grantId", None)
        target.pop("configPath", None)
        links_path.write_text(json.dumps(data, ensure_ascii=False, indent=2))
        refused = self.link(f["id"])
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("--reconfirm", refused.stderr)
        self.assertEqual(self.active(f["id"]), [f_grant])
        repaired = self.link(f["id"], "--reconfirm")
        self.assertEqual(repaired.returncode, 0, repaired.stderr)
        repaired_result = json.loads(repaired.stdout)
        self.assertNotEqual(repaired_result["grantId"], f_grant)
        self.assertEqual(len(self.active(f["id"])), 1)
        self.evidence["reconfirm"] = {"refusedWithoutFlag": True, "repaired": True}

        self.evidence["passed"] = True
        (Path(self.folder.name) / "association.json").write_text(
            json.dumps(self.evidence, ensure_ascii=False, indent=2), encoding="utf-8")
        print("ASSOC-EVIDENCE " + json.dumps(self.evidence, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main(verbosity=2)
