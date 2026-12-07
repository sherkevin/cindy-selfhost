#!/usr/bin/env python3
"""Controlled end-to-end image understanding through the product attachment adapter.

This is the strongest reproducible local check available when aiohttp, boto3,
Chromium and the approved external media gateway are absent:

* the original Host adapter ``groupAction('send')`` uploads the fixture and
  posts the media message over real loopback HTTP;
* the production Chat Server route handlers run on a test-only aiohttp surface;
* the real ``text_runner.Worker`` claims the turn and downloads the signed
  media grant over real loopback HTTP;
* the operator-configured vision interface and text model are real model calls
  (the test skips unless their environment is present);
* the final group message is read back from the Chat Server and must contain
  the exact fixture text.

The test-only transport and in-memory object store are reported explicitly in
the evidence.  It does not claim to use Chromium, SeaweedFS or a real aiohttp
server.  Run with::

    OPEN_CINDY_MEDIA_UNDERSTANDING_BASE_URL=... \
    OPEN_CINDY_MEDIA_UNDERSTANDING_MODEL=... \
    OPEN_CINDY_MEDIA_UNDERSTANDING_TOKEN=... \
    ANTHROPIC_BASE_URL=... ANTHROPIC_AUTH_TOKEN=... \
    python3 selfhost/tests/media_attachment_e2e.py --evidence /tmp/d12-e2e.json
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
for path in (HERE, REPO / "selfhost" / "chat", REPO / "selfhost" / "runner"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from harness import mini_aiohttp  # noqa: E402

mini_aiohttp.install()
from runner_api import RunnerAPI  # noqa: E402
from server import build_app  # noqa: E402
from store import Store  # noqa: E402
from supervisor import Supervisor  # noqa: E402

FIXTURE = HERE / "fixtures" / "d12-image-understanding.png"
EXPECTED = ("AINDY-D12-01", "VISION OK 742")


class Objects:
    """In-memory S3 boundary for the media route; no network storage or credentials."""

    def __init__(self):
        self.bytes = {}
        self.public = ""
        self.upload_base = ""
        self.quota = 64 * 1024 * 1024

    def upload(self, row, _now):
        return self.upload_base + "/upload/" + row["id"]

    def seal(self, _row):
        return "e2e-version-1"

    def open(self, row, _byte_range):
        data = self.bytes[row["id"]]
        return {"Body": io.BytesIO(data), "ContentLength": len(data), "ContentType": row["mime"]}


class BridgeHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        return

    def _read_body(self):
        length = int(self.headers.get("Content-Length", 0) or 0)
        return self.rfile.read(length) if length else b""

    def _send(self, status, body=b"", headers=None):
        self.send_response(status)
        for key, value in (headers or {}).items():
            if key.lower() != "content-length":
                self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _handle(self):
        body = self._read_body()
        path = urlsplit(self.path).path
        if self.command == "PUT" and path.startswith("/upload/"):
            self.server.objects.bytes[path.rsplit("/", 1)[-1]] = body
            self._send(200)
            return
        route, info = self.server.app.router.match(self.command, path)
        if route is None:
            self._send(404, b'{"error":{"code":"NOT_FOUND"}}', {"Content-Type": "application/json"})
            return
        request = mini_aiohttp.Request(self.command, self.path, dict(self.headers), body)
        request.match_info = mini_aiohttp.MatchInfo(info, route)
        handler = route.handler
        for middleware in reversed(self.server.app.middlewares):
            inner = handler
            handler = (lambda mw, nxt: (lambda req: mw(req, nxt)))(middleware, inner)
        try:
            response = asyncio.run_coroutine_threadsafe(handler(request), self.server.loop).result(timeout=120)
        except Exception as error:  # pragma: no cover - diagnostic path
            status = getattr(error, "status", 500)
            code = getattr(error, "code", "INTERNAL")
            self._send(status, json.dumps({"error": {"code": code}}).encode(),
                       {"Content-Type": "application/json"})
            return
        if response is None:
            self._send(204)
            return
        self._send(response.status, response.body,
                   {key: value for key, value in response.headers.items()})

    do_GET = _handle
    do_POST = _handle
    do_PATCH = _handle
    do_PUT = _handle


def start_bridge(app, objects, loop):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), BridgeHandler)
    httpd.daemon_threads = True
    httpd.app, httpd.objects, httpd.loop = app, objects, loop
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    objects.public = objects.upload_base = base
    return httpd, loop, base


def node_send_script(path):
    path.write_text(
        "import { groupAction } from " + json.dumps(str(REPO / "apps/host/src/selfhost-web-groups.mjs")) + ";\n"
        "import fs from 'node:fs';\n"
        "const originalFetch = globalThis.fetch;\n"
        "globalThis.fetch = async (...args) => { const response = await originalFetch(...args); console.error('FETCH', String(args[0]), response.status); return response; };\n"
        "const [base,token,room,owner,bot,fixture,text] = process.argv.slice(2);\n"
        "const request = async (url, method='GET', body) => {\n"
        "  const response = await fetch(base+url,{method,headers:{Authorization:'Bearer '+token,'Content-Type':'application/json'},body:body===undefined?undefined:JSON.stringify(body)});\n"
        "  const raw = await response.text();\n"
        "  if (!response.ok) throw new Error('HTTP '+response.status+': '+raw.slice(0,300));\n"
        "  return raw ? JSON.parse(raw) : null;\n"
        "};\n"
        "const bytes = fs.readFileSync(fixture);\n"
        "const result = await groupAction('send',[{groupId:room,clientId:'d12-e2e-'+Date.now(),text,mentions:{botIds:[bot]},attachments:[{name:'d12-image-understanding.png',mimeType:'image/png',base64:bytes.toString('base64')}]}],{id:owner},request);\n"
        "console.log(JSON.stringify(result));\n"
        "if (!result.ok) process.exit(1);\n",
        encoding="utf-8",
    )


def native_sources(root):
    python = root / "native_model.py"
    python.write_text(
        "import json, os, re, sys, urllib.request\n"
        "prompt=sys.stdin.read()\n"
        "model=os.environ.get('FAKE_MODEL','text-model')\n"
        "session=os.environ.get('FAKE_SESSION','session')\n"
        "base=(os.environ.get('ANTHROPIC_BASE_URL') or '').rstrip('/')\n"
        "token=os.environ.get('ANTHROPIC_AUTH_TOKEN') or os.environ.get('ANTHROPIC_API_KEY') or ''\n"
        "body={'model':model,'messages':[{'role':'system','content':'You are the group assistant. Answer CURRENT_TASK. Return exactly one JSON object with text and mentions. Use IMAGE_UNDERSTANDING facts when present. No Markdown or extra text.'},{'role':'user','content':prompt}],'max_tokens':1200,'temperature':0,'stream':False}\n"
        "request=urllib.request.Request(base+'/chat/completions',data=json.dumps(body).encode(),headers={'Content-Type':'application/json','Authorization':'Bearer '+token})\n"
        "try:\n"
        "    with urllib.request.urlopen(request,timeout=120) as response: payload=json.loads(response.read(2_000_000))\n"
        "    raw=payload['choices'][0]['message']['content'].strip()\n"
        "    raw=re.sub(r'^\\s*```(?:json)?\\s*','',raw)\n"
        "    raw=re.sub(r'\\s*```$','',raw).strip()\n"
        "    try: parsed=json.loads(raw)\n"
        "    except Exception: parsed=None\n"
        "    if isinstance(parsed,dict) and isinstance(parsed.get('text'),str) and isinstance(parsed.get('mentions'),list): result=json.dumps({'text':parsed['text'],'mentions':[]},ensure_ascii=False)\n"
        "    else: result=json.dumps({'text':raw,'mentions':[]},ensure_ascii=False)\n"
        "    print(json.dumps({'is_error':False,'session_id':session,'modelUsage':{model:{'input_tokens':1,'output_tokens':1}},'result':result},ensure_ascii=False))\n"
        "except Exception:\n"
        "    print(json.dumps({'is_error':True,'result':'synthetic native failure','session_id':session}))\n",
        encoding="utf-8",
    )
    source = root / "native_wrapper.c"
    source.write_text(
        "#include <unistd.h>\n#include <stdlib.h>\n#include <string.h>\n"
        "int main(int argc,char**argv){const char*model=\"text-model\";const char*session=\"session\";"
        "for(int i=1;i<argc;i++){if(!strcmp(argv[i],\"--model\")&&i+1<argc)model=argv[++i];"
        "else if(!strcmp(argv[i],\"--session-id\")&&i+1<argc)session=argv[++i];"
        "else if(!strcmp(argv[i],\"--resume\")&&i+1<argc)session=argv[++i];}"
        "setenv(\"FAKE_MODEL\",model,1);setenv(\"FAKE_SESSION\",session,1);"
        "char *args[]={\"/usr/bin/python3\"," + json.dumps(str(python)) + ",NULL};execv(args[0],args);return 127;}\n",
        encoding="utf-8",
    )
    binary = root / "native_wrapper"
    subprocess.run(["gcc", "-O2", "-o", str(binary), str(source)], check=True,
                   capture_output=True, text=True, timeout=60)
    return binary


def run(evidence_path: Path | None) -> int:
    if not FIXTURE.is_file():
        print(json.dumps({"ok": False, "skip": "fixture missing"}))
        return 0
    if not shutil.which("node") or not shutil.which("gcc"):
        print(json.dumps({"ok": False, "skip": "node/gcc missing"}))
        return 0
    if not os.environ.get("ANTHROPIC_BASE_URL") or not any(
            os.environ.get(key) for key in ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY")):
        print(json.dumps({"ok": False, "skip": "text-model environment missing"}))
        return 0
    if not os.environ.get("OPEN_CINDY_MEDIA_UNDERSTANDING_BASE_URL") or not os.environ.get(
            "OPEN_CINDY_MEDIA_UNDERSTANDING_MODEL"):
        print(json.dumps({"ok": False, "skip": "media-interface environment missing"}))
        return 0
    fixture = FIXTURE.read_bytes()
    objects = Objects()
    with tempfile.TemporaryDirectory(prefix="aindy-d12-e2e-") as folder:
        root = Path(folder)
        db = root / "chat.sqlite"
        setup = Store(db)
        owner = setup.create_user("E2E owner")
        owner_id, owner_token = owner["actorId"], owner["token"]
        with setup.transaction(True):
            bot = setup.register_bot(owner_id, {"kind": "bot", "externalId": "e2e-vision", "name": "Vision engineer"})["id"]
            control = Supervisor(setup)
            project = control.create_project(owner_id, "E2E vision project", [bot])["projectId"]
            room = control.create_room(control.project(project), {
                "name": "E2E image room", "leaderId": bot, "memberIds": [bot],
            })["roomId"]
            _, runner_token = RunnerAPI(setup).grant(project, bot)
        loop = asyncio.new_event_loop()
        threading.Thread(target=loop.run_forever, daemon=True).start()
        holder, ready = {}, threading.Event()

        def make_app():
            try:
                holder["app"] = build_app(db, objects=objects)
            except BaseException as error:
                holder["error"] = error
            finally:
                ready.set()

        loop.call_soon_threadsafe(make_app)
        ready.wait()
        if "error" in holder:
            raise holder["error"]
        httpd, loop, base = start_bridge(holder["app"], objects, loop)
        try:
            send_script = root / "send.mjs"
            node_send_script(send_script)
            node = subprocess.run([
                "node", str(send_script), base, owner_token, room, owner_id, bot,
                str(FIXTURE), "What text is written in the image? Reply with the exact two lines.",
            ], cwd=str(REPO), capture_output=True, text=True, timeout=120)
            try:
                send = json.loads(node.stdout.strip().splitlines()[-1]) if node.stdout.strip() else {}
            except Exception:
                send = {"ok": False, "stdout": node.stdout[-500:], "stderr": node.stderr[-500:]}
            if not send.get("ok"):
                result = {"ok": False, "stage": "host-send", "hostAdapterSend": send,
                          "stderr": node.stderr[-1000:]}
            else:
                native = native_sources(root)
                config_path, token_path = root / "runner.json", root / "runner.token"
                state = root / "state"
                state.mkdir(mode=0o700)
                config = {
                    "base_url": base, "actor_id": bot, "role": "Vision engineer",
                    "harness": "claude", "binary": str(native),
                    "model": os.environ["OPEN_CINDY_MEDIA_UNDERSTANDING_MODEL"],
                    "model_env": True,
                    "instructions": "Follow CURRENT_TASK exactly. Return one JSON object with text and mentions.",
                    "members": {},
                    "media_understanding": {
                        "base_url_env": "OPEN_CINDY_MEDIA_UNDERSTANDING_BASE_URL",
                        "model_env": "OPEN_CINDY_MEDIA_UNDERSTANDING_MODEL",
                        "credential_env": "OPEN_CINDY_MEDIA_UNDERSTANDING_TOKEN",
                    },
                }
                config_path.write_text(json.dumps(config), encoding="utf-8")
                os.chmod(config_path, 0o600)
                token_path.write_text(runner_token + "\n", encoding="ascii")
                os.chmod(token_path, 0o600)
                env = {**os.environ}
                runner = subprocess.run([
                    sys.executable, str(REPO / "selfhost/runner/text_runner.py"),
                    "--config", str(config_path), "--state", str(state),
                    "--token-file", str(token_path), "--once",
                ], cwd=str(REPO), env=env, capture_output=True, text=True, timeout=180)
                events = [json.loads(line) for line in runner.stdout.splitlines() if line.startswith("{")]
                import urllib.request
                message_request = urllib.request.Request(
                    base + f"/v1/conversations/{room}/messages?limit=50",
                    headers={"Authorization": "Bearer " + owner_token},
                )
                with urllib.request.urlopen(message_request, timeout=10) as response:
                    messages = json.loads(response.read())
                final = []
                for message in messages:
                    if message.get("authorId") != bot:
                        continue
                    text = "\n".join(block.get("text", "") for block in message.get("content", [])
                                     if isinstance(block, dict) and block.get("type") == "text")
                    if text:
                        final.append({"id": message.get("id"), "text": text})
                complete = [event for event in events if event.get("status") == "completed"]
                failed = [event for event in events if event.get("status") == "failed"]
                result = {
                    "ok": bool(complete) and not failed and any(
                        all(line in item["text"] for line in EXPECTED) for item in final),
                    "productEntry": "apps/host/src/selfhost-web-groups.mjs groupAction('send') with attachment",
                    "chatRoutes": "production build_app handlers on test-only mini_aiohttp",
                    "objectStore": "in-memory S3-compatible fixture",
                    "visionInterface": {
                        "endpointHost": (urlsplit(os.environ["OPEN_CINDY_MEDIA_UNDERSTANDING_BASE_URL"]).hostname),
                        "model": os.environ["OPEN_CINDY_MEDIA_UNDERSTANDING_MODEL"],
                    },
                    "textModel": os.environ["OPEN_CINDY_MEDIA_UNDERSTANDING_MODEL"],
                    "fixtureSha256": __import__("hashlib").sha256(fixture).hexdigest(),
                    "hostAdapterSend": send,
                    "runnerExit": runner.returncode,
                    "runnerEvents": events,
                    "failedEvents": failed,
                    "finalMessages": final,
                    "expectedLines": list(EXPECTED),
                    "limits": "No Chromium, SeaweedFS or real aiohttp server; transport and object store are controlled fixtures.",
                }
                result["ok"] = bool(
                    complete and not failed and any(
                        all(line in item["text"] for line in EXPECTED) for item in final)
                )
            if evidence_path:
                evidence_path.parent.mkdir(parents=True, exist_ok=True)
                evidence_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                os.chmod(evidence_path, 0o600)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result.get("ok") else 1
        finally:
            httpd.shutdown()
            httpd.server_close()
            loop.call_soon_threadsafe(loop.stop)
            setup.db.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path)
    args = parser.parse_args()
    return run(args.evidence)


if __name__ == "__main__":
    raise SystemExit(main())
