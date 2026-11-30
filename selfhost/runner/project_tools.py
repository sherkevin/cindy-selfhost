"""Private, one-turn Claude MCP. A leased worker forwards only fixed file actions."""

import contextlib
import hmac
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import sys
import tempfile
import threading
import uuid


def spec(name, description, properties):
    return {
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": properties,
            "required": list(properties),
            "additionalProperties": False,
        },
    }


NAME = {"type": "string", "description": "An exact basename returned by list_files."}
TOOLS = [
    spec("list_files", "List allowed files and whether you can write each file.", {}),
    spec(
        "read_file",
        "Read the current UTF-8 file and its revision hash. An absent file has a null hash.",
        {"name": NAME},
    ),
    spec(
        "write_file",
        "Save the whole file. To update, first read_file then pass its exact hash. To create, use null.",
        {
            "name": NAME,
            "text": {"type": "string"},
            "previousSha256": {"type": ["string", "null"]},
        },
    ),
    spec(
        "check_delivery",
        "Run the project's fixed acceptance checks and return actual file hashes and pass/fail for each.",
        {},
    ),
]


@contextlib.contextmanager
def project_tools(lane, invoke):
    secret = secrets.token_urlsafe(32)

    class Forward(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            if (
                self.path != "/tool"
                or not hmac.compare_digest(
                    self.headers.get("Authorization", ""), "Bearer " + secret
                )
                or self.headers.get("Content-Type") != "application/json"
            ):
                self.send_error(403)
                return
            size = self.headers.get("Content-Length", "")
            if (
                not size.isascii()
                or not size.isdecimal()
                or len(size) > 6
                or not 0 < int(size) <= 220000
            ):
                self.send_error(400)
                return
            try:
                item = json.loads(self.rfile.read(int(size)))
                if (
                    set(item) != {"tool", "arguments"}
                    or item["tool"] not in {t["name"] for t in TOOLS}
                    or not isinstance(item["arguments"], dict)
                ):
                    raise ValueError("Invalid tool request")
                result = {
                    "data": invoke(item["tool"], item["arguments"], uuid.uuid4().hex)
                }
            except Exception as error:
                code = getattr(error, "code", "")
                result = {
                    "error": code
                    if isinstance(code, str)
                    and code.isascii()
                    and code.replace("_", "").isalnum()
                    else "FILE_ACTION_FAILED"
                }
            encoded = json.dumps(result).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Forward)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with tempfile.TemporaryDirectory(dir=lane, prefix="file-turn-") as temp:
            profile = Path(temp) / "endpoint.json"
            profile.write_text(
                json.dumps({"port": server.server_port, "secret": secret}),
                encoding="utf-8",
            )
            profile.chmod(0o600)
            cfg = Path(temp) / "mcp.json"
            cfg.write_text(
                json.dumps(
                    {
                        "mcpServers": {
                            "project": {
                                "command": sys.executable,
                                "args": [str(Path(__file__).resolve()), str(profile)],
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            yield str(cfg)
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def stdio(profile):
    cfg = json.loads(profile.read_text(encoding="utf-8"))
    for line in sys.stdin:
        request = json.loads(line)
        if "id" not in request:
            continue
        method = request.get("method")
        response = {"jsonrpc": "2.0", "id": request["id"]}
        if method == "initialize":
            result = {
                "protocolVersion": request["params"]["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "project", "version": "1.0"},
            }
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            p = request["params"]
            wire = json.dumps(
                {"tool": p["name"], "arguments": p.get("arguments", {})}
            ).encode()
            conn = http.client.HTTPConnection("127.0.0.1", cfg["port"], timeout=20)
            try:
                conn.request(
                    "POST",
                    "/tool",
                    wire,
                    {
                        "Authorization": "Bearer " + cfg["secret"],
                        "Content-Type": "application/json",
                    },
                )
                upstream = conn.getresponse()
                if upstream.status != 200:
                    raise OSError("Job capability unavailable")
                doc = json.loads(upstream.read(524288))
                result = {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(
                                doc.get("data", doc), ensure_ascii=False
                            ),
                        }
                    ],
                    "isError": "error" in doc,
                }
            except (OSError, ValueError, http.client.HTTPException):
                result = {
                    "content": [{"type": "text", "text": "Job capability unavailable"}],
                    "isError": True,
                }
            finally:
                conn.close()
        elif method == "ping":
            result = {}
        else:
            response["error"] = {"code": -32601, "message": "Method not found"}
            result = None
        if result is not None:
            response["result"] = result
        print(json.dumps(response), flush=True)


if __name__ == "__main__":
    stdio(Path(sys.argv[1]))
