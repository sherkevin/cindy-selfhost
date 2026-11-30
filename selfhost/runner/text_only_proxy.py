"""Constrain the local Codex fixture to text responses before handing data to the CLI."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import http.client
import json
import threading
from urllib.parse import urlsplit


def validate_item(item):
    if not isinstance(item, dict) or item.get("type") not in ("message", "reasoning"):
        raise ValueError("Only text output is accepted")
    if item["type"] == "message":
        if item.get("role") != "assistant" or not all(
                isinstance(block, dict) and block.get("type") in {"output_text", "refusal"}
                for block in item.get("content", [])):
            raise ValueError("Unexpected output content")


def validate_stream(stream):
    allowed = {"response.created", "response.in_progress", "response.completed",
               "response.output_item.added", "response.output_item.done",
               "response.output_text.delta", "response.output_text.done",
               "response.content_part.added", "response.content_part.done"}
    decoded = stream.decode("utf-8").replace("\r\n", "\n")
    frames = []
    for block in decoded.strip().split("\n\n"):
        lines = [line for line in block.splitlines() if line.startswith("data:")]
        if not lines:
            continue
        event = json.loads("\n".join(line[5:].lstrip() for line in lines))
        kind = event.get("type")
        if kind not in allowed:
            raise ValueError("Unsupported backend event")
        if kind in ("response.created", "response.in_progress", "response.completed"):
            for item in event["response"].get("output", []):
                validate_item(item)
        if kind.startswith("response.output_item."):
            validate_item(event["item"])
        if kind.startswith("response.content_part.") and event["part"].get("type") not in {"output_text", "refusal"}:
            raise ValueError("Unexpected backend content")
        frames.append((kind, event))
    if not frames or frames[-1][0] != "response.completed":
        raise ValueError("Missing completed text response")
    # Construct each event's type from the validated JSON, ignoring any separate
    # SSE event name supplied by the model server.
    return "".join("event: " + kind + "\ndata: " + json.dumps(event) + "\n\n" for kind, event in frames).encode()


@contextmanager
def codex_text_only(base_url):
    target = urlsplit(base_url)
    if target.hostname not in {"127.0.0.1", "localhost", "::1"} or target.scheme != "http":
        raise ValueError("Codex fixture must be on loopback HTTP")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            if self.path != "/v1/responses":
                return self.send_error(404)
            upstream = http.client.HTTPConnection(target.hostname, target.port or 80, timeout=120)
            try:
                count = int(self.headers.get("Content-Length", 0))
                if not 0 < count <= 4_000_000:
                    raise ValueError("Invalid request length")
                body = json.loads(self.rfile.read(count))
                body["tools"] = []
                body["tool_choice"] = "none"
                payload = json.dumps(body).encode()
                upstream.request("POST", target.path.rstrip("/") + "/responses", payload,
                                 headers={"Content-Type":"application/json", "Accept":"text/event-stream"})
                response = upstream.getresponse()
                if response.status != 200:
                    raise ValueError("Backend unavailable")
                raw = response.read(4_000_001)
                if len(raw) > 4_000_000:
                    raise ValueError("Response too long")
                output = validate_stream(raw)
            except (ValueError, KeyError, TypeError, OSError, http.client.HTTPException):
                return self.send_error(502, "Text response refused")
            finally:
                upstream.close()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(output)))
            self.end_headers()
            self.wfile.write(output)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1"
    finally:
        server.shutdown()
        server.server_close()
