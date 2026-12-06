"""Isolated original-renderer B01 partner acceptance.

Creates a fresh preview profile, starts the original Web Host/renderer from this
worktree, logs in with a fresh isolated email through a loopback SMTP sink, and
drives partner create/profile/avatar/import controls in a real Chromium browser.
"""

import argparse
import json
import os
import re
from email import policy
from email.parser import BytesParser
from pathlib import Path
import shutil
import socket
import socketserver
import subprocess
import sys
import threading
import time
import urllib.request

HERE = Path(__file__).resolve()
WORKTREE = HERE.parents[3]
NODE = Path("/media/data3/dengkw/projects/cli-agent-benchmark/20261201-094308/tools/node/"
            "node_modules/node/bin/node")
CHROME = Path("/media/data3/dengkw/projects/cindy-selfhost-work/verify/direct-claude-20261202/"
              "task-ui-build/dl/chrome-headless-shell-linux64/chrome-headless-shell")
TASK_UI = Path("/media/data3/dengkw/projects/cindy-selfhost-work/verify/direct-claude-20261202/"
               "worktrees/task-ui")


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Mail(socketserver.StreamRequestHandler):
    def handle(self):
        def say(line):
            self.wfile.write((line + "\r\n").encode())
        say("220 S03")
        for raw in self.rfile:
            command = raw.decode(errors="replace").strip()
            verb = command.split(" ", 1)[0].upper()
            if verb in ("EHLO", "HELO"):
                say("250 S03")
            elif verb == "DATA":
                say("354 start")
                chunks = []
                for body in self.rfile:
                    if body.rstrip(b"\r\n") == b".":
                        break
                    chunks.append(body)
                message = BytesParser(policy=policy.default).parsebytes(b"".join(chunks))
                text = message.get_body(preferencelist=("plain",)).get_content()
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
            return {"ok": 200 <= response.status < 300, "status": response.status,
                    "body": response.read(600).decode(errors="replace")}
    except Exception as error:  # noqa: BLE001 - recorded as evidence
        return {"ok": False, "error": str(error)}


def tcp_open(port):
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=5):
            return {"ok": True}
    except OSError as error:
        return {"ok": False, "error": str(error)}


def run(command, *, env, cwd, timeout):
    return subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True,
                          timeout=timeout)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", type=Path, required=True)
    parser.add_argument("--email", default="s03-owner@example.test")
    args = parser.parse_args()
    os.umask(0o077)
    root = args.dir.resolve()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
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
    import_dir = root / "import-source"
    import_dir.mkdir(mode=0o700)
    (import_dir / "source.json").write_text(json.dumps({
        "name": "B01 synthetic directory",
        "externalId": "b01-directory-partner",
        "description": "Synthetic directory used by the isolated B01 acceptance",
        "avatarBase64": "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=",
    }), encoding="utf-8")
    base = {**os.environ, "OPEN_CINDY_SMTP_HOST": "127.0.0.1",
            "CINDY_SELFHOST_IMPORT_DIR": str(import_dir),
            "CINDY_SELFHOST_BOT_CATALOG": json.dumps([{
                "harness": "claude", "model": "synthetic-model",
                "providerId": "synthetic-provider", "providerName": "synthetic-provider",
            }]),
            "OPEN_CINDY_SMTP_PORT": str(smtp.server_address[1]),
            "OPEN_CINDY_SMTP_MODE": "loopback",
            "OPEN_CINDY_SMTP_FROM": "test@example.test",
            "PATH": str(NODE.parent) + os.pathsep + os.environ.get("PATH", "")}
    launcher = WORKTREE / "selfhost/deploy/original-web.py"
    preview = WORKTREE / "selfhost/deploy/preview-release.py"
    server_py = WORKTREE / "selfhost/chat/server.py"
    started = None
    stopped = None
    result = 1
    try:
        init = run([python, str(preview), "init", "--data-dir", str(profile), "--name", "QA Owner",
                    "--real", "--partner", "B01 Partner", "--project-name", "B01 Project",
                    "--claude", "/home/dengkw/.local/bin/claude",
                    "--port", str(port), "--ui-port", str(ui), "--json"], env=base, cwd=root, timeout=300)
        (root / "init.json").write_text(init.stdout + init.stderr)
        if init.returncode:
            raise RuntimeError("preview init failed")
        config = json.loads((profile / "config.json").read_text())
        account = json.loads((profile / "account.json").read_text())
        bind = run([python, str(server_py), "--db", config["database"], "bind-email",
                    account["actorId"], args.email], env=base, cwd=root, timeout=60)
        if bind.returncode:
            raise RuntimeError("bind-email failed")
        other_email = "b01-other@example.test"
        other = run([python, str(server_py), "--db", config["database"], "init-email",
                     other_email, "Other Owner"], env=base, cwd=root, timeout=60)
        if other.returncode:
            raise RuntimeError("second account init failed")
        # The Host requires the workspace tsx path; use the already-installed task-ui deps.
        modules = WORKTREE / "node_modules"
        if not modules.exists():
            modules.symlink_to(TASK_UI / "node_modules")
        candidate = subprocess.check_output(
            ["git", "-C", str(WORKTREE), "rev-parse", "HEAD"], text=True).strip()
        started = run([python, str(launcher), "start", "--profile", str(profile),
                       "--repo", str(WORKTREE), "--backend-repo", str(WORKTREE),
                       "--room-name", "B01 Project Room", "--json"],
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
        evidence = {
            "profile": str(profile), "entry": entry, "candidate": candidate, "killedRunners": killed,
            "initExit": init.returncode, "startExit": started.returncode,
            "startSignal": started.returncode if started.returncode < 0 else None,
            "health": {
                "host": health(f"http://127.0.0.1:{entry['ports']['host']}/health"),
                "chat": tcp_open(entry["ports"]["chat"]),
            },
            "modelTasks": "baseline original-web run-2jcd4mdf (real DeepSeek reply)",
        }
        env = {**base, "REAL_E2E_ROOT": str(root), "CINDY_WORKTREE": str(WORKTREE),
               "BACKEND_REPO": str(WORKTREE), "HOST_ORIGIN": entry["urls"]["root"].rstrip("/"),
               "PROFILE_DIR": str(profile), "ROOM_ID": entry["room"]["roomId"],
               "ROOM_NAME": "B01 Project Room", "ACCOUNT_EMAIL": args.email,
               "MAIL_FILE": str(mail_file), "CHROME_BIN": str(CHROME), "PYTHON": python,
               "PARTNER_LAUNCHER": str(launcher),
               "CHAT_BASE": f"http://127.0.0.1:{entry['ports']['chat']}",
               "ACCOUNT_TOKEN": account["token"],
               "PARTNER_ID": config["real"]["partners"][0]["partnerId"],
               "CANDIDATE_SHA": candidate, "IMPORT_DIR": str(import_dir),
               "SECOND_EMAIL": other_email, "ROOM_ID": entry["room"]["roomId"]}
        browser = run([str(NODE), str(HERE.with_name("b01_partner_web.mjs"))],
                      env=env, cwd=root, timeout=1200)
        (root / "browser.log").write_text(browser.stdout + browser.stderr)
        (root / "result.json").write_text(json.dumps({
            **evidence, "browserExit": browser.returncode,
            "browserSignal": browser.returncode if browser.returncode < 0 else None,
            "stdout": browser.stdout[-4000:], "stderr": browser.stderr[-4000:],
        }, ensure_ascii=False, indent=2))
        result = browser.returncode
    finally:
        if started is not None:
            stopped = run([python, str(launcher), "stop", "--profile", str(profile), "--json"],
                          env=base, cwd=root, timeout=120)
            (root / "stop.json").write_text(json.dumps({
                "exit": stopped.returncode,
                "signal": stopped.returncode if stopped.returncode < 0 else None,
                "stdout": stopped.stdout[-4000:], "stderr": stopped.stderr[-4000:],
            }, ensure_ascii=False, indent=2))
        smtp.shutdown()
        smtp.server_close()
    return result


if __name__ == "__main__":
    sys.exit(main())
