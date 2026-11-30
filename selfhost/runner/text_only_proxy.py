"""Constrain the local Codex fixture to text responses before handing data to the CLI."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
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
def codex_text_only(base_url, *, access_key, provider_token=None, model=None):
    target = urlsplit(base_url)
    local = target.hostname in {"127.0.0.1", "localhost", "::1"}
    if not provider_token and (not local or target.scheme != "http"):
        raise ValueError("Codex fixture must be on loopback HTTP")
    if provider_token and (not model or (target.scheme != "https" and not (local and target.scheme == "http"))):
        raise ValueError("Expected a pinned model and a secure operator endpoint")
    gate = threading.Lock()
    charged = False

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            nonlocal charged
            if self.path != "/v1/responses":
                return self.send_error(404)
            if not hmac.compare_digest(self.headers.get("Authorization", ""), "Bearer " + access_key):
                return self.send_error(401)
            cls = http.client.HTTPSConnection if target.scheme == "https" else http.client.HTTPConnection
            upstream = cls(target.hostname, target.port, timeout=120)
            try:
                count = int(self.headers.get("Content-Length", 0))
                if not 0 < count <= 4_000_000:
                    raise ValueError("Invalid request length")
                body = json.loads(self.rfile.read(count))
                body["tools"] = []
                body["tool_choice"] = "none"
                headers = {"Content-Type":"application/json","Accept":"text/event-stream"}
                path = target.path.rstrip("/") + "/responses"
                if provider_token:
                    if body.get("model") != model:
                        raise ValueError("Model mismatch")
                    body = provider_input(body, model)
                    headers.update({"Authorization":"Bearer " + provider_token, "Accept":"application/json"})
                    prefix = target.path.rstrip("/")
                    path = prefix + ("/responses" if prefix.endswith("/v1") else "/v1/responses")
                    with gate:
                        if charged:
                            return self.send_error(429, "One model turn per lease")
                        charged = True
                payload = json.dumps(body).encode()
                upstream.request("POST", path, payload, headers=headers)
                response = upstream.getresponse()
                if response.status != 200:
                    raise ValueError("Backend unavailable")
                raw = response.read(4_000_001)
                if len(raw) > 4_000_000:
                    raise ValueError("Response too long")
                output = provider_output(json.loads(raw)) if provider_token else validate_stream(raw)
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


def provider_input(body, model):
    messages = []
    for item in body["input"]:
        if item.get("type", "message") != "message":
            if item.get("type") == "reasoning":
                continue
            raise ValueError("Only text conversation history can be forwarded")
        role = item.get("role")
        if role not in {"developer","system","user","assistant"}:
            raise ValueError("Invalid message role")
        content = item["content"]
        if isinstance(content, list):
            if not all(block.get("type") in {"input_text","output_text","text"} for block in content):
                raise ValueError("Only text conversation content can be forwarded")
            content = "\n".join(block["text"] for block in content)
        if not isinstance(content, str):
            raise ValueError("Invalid message content")
        messages.append({"role":role,"content":content})
    if not any(m["role"] == "user" for m in messages):
        raise ValueError("No user turn")
    safe = {"model":model,"input":messages,"store":False,"stream":False,"tools":[],"max_output_tokens":4096}
    if isinstance(body.get("instructions"), str):
        safe["instructions"] = body["instructions"]
    return safe


def provider_output(response):
    if response.get("object") != "response" or response.get("status") != "completed":
        raise ValueError("Incomplete upstream response")
    output = response["output"]
    for item in output:
        validate_item(item)
    messages = [item for item in output if item["type"] == "message"]
    if len(messages) != 1:
        raise ValueError("Expected one real assistant message")
    item = messages[0]
    text = "".join(block["text"] for block in item["content"] if block["type"] == "output_text")
    if not text:
        raise ValueError("No real provider output text")
    clean = {"id":item["id"],"type":"message","role":"assistant","status":"completed",
             "content":[{"type":"output_text","text":text,"annotations":[]}]}
    complete = {key:response[key] for key in ("id","object","created_at","model","status","usage") if key in response}
    complete["output"] = [clean]
    frames = [("response.created", {"response":{**complete,"status":"in_progress","output":[]}}),
              ("response.output_item.added", {"output_index":0,"item":{**clean,"status":"in_progress","content":[]}}),
              ("response.output_text.delta", {"item_id":clean["id"],"output_index":0,"content_index":0,"delta":text}),
              ("response.output_item.done", {"output_index":0,"item":clean}),
              ("response.completed", {"response":complete})]
    return "".join("event: " + kind + "\ndata: " + json.dumps({"sequence_number":n,"type":kind,**data}) + "\n\n"
                   for n,(kind,data) in enumerate(frames)).encode()
