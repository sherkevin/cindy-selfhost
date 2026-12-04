"""Isolated original-renderer D02-02 acceptance.

One fresh preview profile, two synthetic email accounts, one real partner bot and a
real Chat Server. The owner changes the partner's group tool grant through the original
settings UI; the member reads the authorization notice and the eventual result in the
original group timeline. Only the accounts, the partner and the workspace manifest are
fixtures. Every child is stopped by this run's recorded PID.
"""

import argparse
import json
import os
import re
import shutil
import socket
import socketserver
import subprocess
import sys
import threading
import time
import urllib.request
from email import policy
from email.parser import BytesParser
from pathlib import Path

HERE = Path(__file__).resolve()
WORKTREE = HERE.parents[3]
# Test-tool locations are injected by the runner; no machine path is committed.
NODE = Path(os.environ.get("D02_NODE") or shutil.which("node") or "node")
CHROME = Path(os.environ.get("D02_CHROME") or shutil.which("chrome-headless-shell")
              or "chrome-headless-shell")
CLAUDE = Path(os.environ.get("D02_CLAUDE") or shutil.which("claude") or "claude")
TASK_UI = Path(os.environ.get("D02_TASK_UI") or (WORKTREE.parent / "task-ui"))
OWNER_EMAIL = "d02-owner@example.test"
MEMBER_EMAIL = "d02-member@example.test"


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Mail(socketserver.StreamRequestHandler):
    def handle(self):
        def say(line):
            self.wfile.write((line + "\r\n").encode())
        say("220 D02")
        for raw in self.rfile:
            command = raw.decode(errors="replace").strip()
            verb = command.split(" ", 1)[0].upper()
            if verb in ("EHLO", "HELO"):
                say("250 D02")
            elif verb == "DATA":
                say("354 start")
                chunks = []
                for body in self.rfile:
                    if body.rstrip(b"\r\n") == b".":
                        break
                    chunks.append(body)
                message = BytesParser(policy=policy.default).parsebytes(b"".join(chunks))
                try:
                    text = message.get_body(preferencelist=("plain",)).get_content()
                except Exception:  # noqa: BLE001 - a malformed fixture email is ignored
                    text = ""
                code = re.search(r"(?<!\d)\d{6}(?!\d)", text)
                if code:
                    with (self.server.mail_file).open("a") as out:
                        out.write(code[0] + "\n")
                say("250 accepted")
            elif verb == "QUIT":
                say("221 bye")
                break
            else:
                say("250 ok")


def health(url):
    try:
        with urllib.request.urlopen(url, timeout=15) as response:
            return {"ok": 200 <= response.status < 300, "status": response.status}
    except Exception as error:  # noqa: BLE001 - recorded as evidence
        return {"ok": False, "error": str(error)}


def run(command, *, env, cwd, timeout):
    return subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True,
                          timeout=timeout)


def prepare_build():
    """The shared, already-built task-ui renderer and dependencies are not committed."""
    modules = WORKTREE / "node_modules"
    if not modules.exists():
        modules.symlink_to(TASK_UI / "node_modules")
    vite = WORKTREE / "apps" / "desktop" / ".vite"
    if not vite.exists():
        vite.symlink_to(TASK_UI / "apps" / "desktop" / ".vite")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    root = args.dir.resolve()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    prepare_build()
    profile = root / "profile"
    mail_file = root / "mail.txt"
    mail_file.touch()
    python = sys.executable
    smtp = socketserver.ThreadingTCPServer(("127.0.0.1", free_port()), Mail)
    smtp.mail_file = mail_file
    threading.Thread(target=smtp.serve_forever, daemon=True).start()
    port, ui = free_port(), free_port()
    while ui == port:
        ui = free_port()
    base = {**os.environ, "OPEN_CINDY_SMTP_HOST": "127.0.0.1",
            "OPEN_CINDY_SMTP_PORT": str(smtp.server_address[1]),
            "OPEN_CINDY_SMTP_MODE": "loopback",
            "OPEN_CINDY_SMTP_FROM": "test@example.test",
            "PATH": str(NODE.parent) + os.pathsep + os.environ.get("PATH", "")}
    launcher = WORKTREE / "selfhost/deploy/original-web.py"
    preview = WORKTREE / "selfhost/deploy/preview-release.py"
    server_py = WORKTREE / "selfhost/chat/server.py"
    started = None
    result = 1
    setup = {}
    try:
        init = run([python, str(preview), "init", "--data-dir", str(profile), "--name", "D02 Owner",
                    "--real", "--partner", "D02 Partner", "--project-name", "D02 Project",
                    "--claude", str(CLAUDE),
                    "--port", str(port), "--ui-port", str(ui), "--json"], env=base, cwd=root, timeout=300)
        (root / "init.json").write_text(init.stdout + init.stderr)
        if init.returncode:
            raise RuntimeError("preview init failed")
        config = json.loads((profile / "config.json").read_text())
        account = json.loads((profile / "account.json").read_text())
        bind = run([python, str(server_py), "--db", config["database"], "bind-email",
                    account["actorId"], OWNER_EMAIL], env=base, cwd=root, timeout=60)
        if bind.returncode:
            raise RuntimeError("bind-email failed")
        started = run([python, str(launcher), "start", "--profile", str(profile),
                       "--repo", str(WORKTREE), "--backend-repo", str(WORKTREE),
                       "--room-name", "D02 Project Room", "--link-harness", "--json"],
                      env=base, cwd=root, timeout=900)
        (root / "start.json").write_text(started.stdout + started.stderr)
        if started.returncode:
            raise RuntimeError("original-web start failed")
        entry = json.loads(started.stdout)
        state = json.loads((profile / "original-web/state.json").read_text())
        killed = []
        for record in state.get("processes", []):
            if not str(record.get("label", "")).startswith("runner"):
                continue
            pid = int(record["pid"])
            try:
                stat = Path(f"/proc/{pid}/stat").read_text().split()
                if stat[21] != str(record.get("startTime")):
                    continue
                os.kill(pid, 9)
                killed.append(pid)
            except (OSError, IndexError):
                continue
        # The second synthetic person, the delivery policy and the partner's room grant.
        second = json.loads(run([python, str(server_py), "--db", config["database"],
                                 "init-email", MEMBER_EMAIL, "Synthetic Member"],
                                env=base, cwd=root, timeout=60).stdout)
        sys.path.insert(0, str(WORKTREE / "selfhost" / "chat"))
        from delivery import config as delivery_config
        from store import Store, digest
        store = Store(Path(config["database"]))
        try:
            with store.transaction(True):
                session = store.auth.personal_login(
                    second["actorId"], str(time.time_ns()), "web", int(time.time()))
            second["token"] = session["accessToken"]
            project = config["real"]["projectId"]
            partner = config["real"]["partners"][0]["partnerId"]
            room = entry["room"]["roomId"]
            with store.transaction(True):
                store.db.execute("INSERT OR IGNORE INTO members VALUES(?,?,'member')",
                                 (room, second["actorId"]))
                if not store.db.execute("SELECT 1 FROM member_access WHERE room=? AND actor=?",
                                        (room, partner)).fetchone():
                    store.db.execute("INSERT INTO member_access VALUES(?,?,?,?)",
                                     (room, partner, "chat", 1))
                store.db.execute("INSERT INTO recruit_limits(project,slots) VALUES(?,16) "
                                 "ON CONFLICT(project) DO UPDATE SET slots=excluded.slots", (project,))
                host = store.db.execute("SELECT id FROM recruit_hosts WHERE project=? AND label=?",
                                        (project, "D02 UI host")).fetchone()
                if host is None:
                    hid = "d02-" + str(time.time_ns())
                    store.db.execute("INSERT INTO recruit_hosts(id,project,label,secret,slots,expires) "
                                     "VALUES(?,?,?,?,?,?)",
                                     (hid, project, "D02 UI host", digest("unused-" + hid), 16,
                                      int(time.time()) + 3600))
                else:
                    hid = host["id"]
                template = store.db.execute("SELECT key FROM recruit_templates WHERE project=? AND bot=?",
                                            (project, partner)).fetchone()
                key = template["key"] if template else "d02_access"
                if template is None:
                    store.db.execute("INSERT INTO recruit_templates"
                                     "(project,key,role,host,harness,bot,enabled) VALUES(?,?,?,?,?,?,1)",
                                     (project, key, "D02 Partner Role", hid, "claude", partner))
            objects = root / "delivery"
            objects.mkdir(mode=0o700)
            delivery_config(store.db, project, room, objects, {
                "files": ["index.html"],
                "roles": {key: {"read": ["index.html"], "write": ["index.html"], "check": False}},
                "checks": [],
            })
            token = Path(config["real"]["partners"][0]["tokenFile"]).read_text().strip()
            with store.transaction(True):
                changed = store.db.execute(
                    "UPDATE runner_grants SET room=? WHERE token_hash=?",
                    (room, digest(token))).rowcount
                if not changed:
                    store.db.execute(
                        "INSERT INTO runner_grants(id,project,bot,token_hash,expires,room) "
                        "VALUES(?,?,?,?,?,?)",
                        ("d02-" + str(time.time_ns()), project, partner, digest(token),
                         int(time.time()) + 3600, room))
            setup = {"project": project, "partner": partner, "room": room,
                     "secondActor": second["actorId"], "templateKey": key,
                     "killedRunners": killed}
        finally:
            store.db.close()
        (root / "setup.json").write_text(json.dumps(setup, indent=2))
        env = {**base, "REAL_E2E_ROOT": str(root), "CINDY_WORKTREE": str(WORKTREE),
               "BACKEND_REPO": str(WORKTREE), "HOST_ORIGIN": entry["urls"]["root"].rstrip("/"),
               "PROFILE_DIR": str(profile), "ROOM_ID": entry["room"]["roomId"],
               "ROOM_NAME": "D02 Project Room", "OWNER_EMAIL": OWNER_EMAIL,
               "MEMBER_EMAIL": MEMBER_EMAIL, "MAIL_FILE": str(mail_file),
               "CHROME_BIN": str(CHROME), "PYTHON": python, "PARTNER_LAUNCHER": str(launcher),
               "CHAT_BASE": f"http://127.0.0.1:{entry['ports']['chat']}",
               "ACCOUNT_TOKEN": account["token"], "SECOND_TOKEN": second["token"],
               "SECOND_ACTOR": second["actorId"],
               "PARTNER_ID": setup["partner"],
               "PARTNER_TOKEN": Path(config["real"]["partners"][0]["tokenFile"]).read_text().strip(),
               "CANDIDATE_SHA": subprocess.check_output(
                   ["git", "-C", str(WORKTREE), "rev-parse", "HEAD"], text=True).strip()}
        browser = run([str(NODE), str(HERE.with_name("d02_authorization.mjs"))],
                      env=env, cwd=root, timeout=1200)
        (root / "browser.log").write_text(browser.stdout + browser.stderr)
        (root / "result.json").write_text(json.dumps({
            "setup": setup, "entry": entry, "candidate": env["CANDIDATE_SHA"],
            "health": {"host": health(f"http://127.0.0.1:{entry['ports']['host']}/health")},
            "browserExit": browser.returncode,
            "stdout": browser.stdout[-4000:], "stderr": browser.stderr[-4000:],
        }, ensure_ascii=False, indent=2))
        result = browser.returncode
    finally:
        if started is not None:
            stopped = run([python, str(launcher), "stop", "--profile", str(profile), "--json"],
                          env=base, cwd=root, timeout=120)
            (root / "stop.json").write_text(json.dumps({
                "exit": stopped.returncode, "stdout": stopped.stdout[-4000:],
                "stderr": stopped.stderr[-4000:]}, ensure_ascii=False, indent=2))
        smtp.shutdown()
        smtp.server_close()
    return result


if __name__ == "__main__":
    sys.exit(main())
