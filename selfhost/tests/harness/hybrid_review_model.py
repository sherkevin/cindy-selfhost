"""Single-run model delegation for two synthetic Windows review inputs."""
from contextlib import contextmanager
import hmac
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import secrets
import threading
from urllib.parse import urlsplit


POLICY = ('You are the Review engineer checking the current synthetic submission. '
          'If the current submission is REV_ONE 41, ask for correction by returning '
          '{"text":"REWORK: please correct the value to 42.","mentions":["Implementation engineer"]}. '
          'If the current submission is REV_TWO 42, accept it by returning '
          '{"text":"PASS_CHECK: confirmed 42.","mentions":["Project lead"]}. '
          'Output just the JSON object for the current submission.')


def current_submission(messages):
    turns = []
    for entry in messages:
        if entry.get("role") != "user":
            continue
        data = entry.get("content")
        if isinstance(data, list):
            data = "\n".join(block["text"] for block in data if block.get("type") == "text")
        if not isinstance(data, str):
            continue
        raw = data.replace("\r\n", "\n")
        if "CURRENT_TASK\n" not in raw:
            continue
        obj, _ = json.JSONDecoder().raw_decode(raw.rsplit("CURRENT_TASK\n", 1)[1].lstrip())
        text = obj["text"].strip()
        if text not in ("REV_ONE 41","REV_TWO 42"):
            raise ValueError("Input outside synthetic review allowlist")
        turns.append(text)
    if not turns:
        raise ValueError("No synthetic submission found")
    return turns[-1]


def text_stream(reply):
    blocks = [b for b in reply["content"] if b.get("type") == "text"]
    if not blocks or any(b.get("type") not in ("text","thinking","redacted_thinking") for b in reply["content"]):
        raise ValueError("Expected upstream text")
    summary = {k:reply[k] for k in ("id","type","role","model")}
    usage = reply.get("usage", {})
    events = [("message_start",{"message":{**summary,"content":[],"stop_reason":None,"stop_sequence":None,
                                          "usage":{"input_tokens":usage.get("input_tokens",0),"output_tokens":0}}})]
    for i, block in enumerate(blocks):
        events.extend([("content_block_start",{"index":i,"content_block":{"type":"text","text":""}}),
                       ("content_block_delta",{"index":i,"delta":{"type":"text_delta","text":block["text"]}}),
                       ("content_block_stop",{"index":i})])
    events.extend([("message_delta",{"delta":{"stop_reason":"end_turn","stop_sequence":None},
                                    "usage":{"output_tokens":usage.get("output_tokens",0)}}),("message_stop",{})])
    return "".join("event: "+kind+"\ndata: "+json.dumps({"type":kind,**data})+"\n\n" for kind,data in events).encode()


@contextmanager
def delegated_model(base, credentials, model):
    secret = secrets.token_urlsafe(32)
    target = urlsplit(base)
    seen = []
    diagnostic = []
    lock = threading.Lock()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):
            pass

        def do_POST(self):
            if urlsplit(self.path).path != "/v1/messages":
                return self.send_error(404)
            bearer = self.headers.get("Authorization","").removeprefix("Bearer ")
            if not (hmac.compare_digest(secret,bearer) or hmac.compare_digest(secret,self.headers.get("x-api-key",""))):
                return self.send_error(401)
            cls = http.client.HTTPSConnection if target.scheme == "https" else http.client.HTTPConnection
            con = cls(target.hostname,target.port,timeout=90)
            try:
                size = int(self.headers.get("Content-Length",0))
                if not 0 < size < 1_000_000:
                    raise ValueError("size")
                data = json.loads(self.rfile.read(size))
                if data.get("model") not in (model,model.removesuffix("[1m]")) or data.get("tools"):
                    raise ValueError("policy")
                latest = current_submission(data["messages"])
                with lock:
                    expected = ("REV_ONE 41","REV_TWO 42")
                    if len(seen) >= len(expected) or latest != expected[len(seen)]:
                        raise ValueError("turn order")
                    seen.append(latest)
                # Only the fixed synthetic policy and exact short submission may leave this host.
                body = {"model":data["model"], "system":POLICY, "messages":[{"role":"user","content":latest}],
                        "max_tokens":2048, "stream":False}
                headers = {"Content-Type":"application/json","anthropic-version":"2023-06-01"}
                if credentials.get("ANTHROPIC_AUTH_TOKEN"):
                    headers["Authorization"] = "Bearer " + credentials["ANTHROPIC_AUTH_TOKEN"]
                else:
                    headers["x-api-key"] = credentials["ANTHROPIC_API_KEY"]
                prefix = target.path.rstrip("/")
                path = prefix + ("/messages" if prefix.endswith("/v1") else "/v1/messages")
                con.request("POST",path,json.dumps(body).encode(),headers)
                upstream = con.getresponse()
                payload = upstream.read(1_000_001)
                if upstream.status != 200 or len(payload)>1_000_000:
                    diagnostic.append("provider-http-"+str(upstream.status))
                    raise ValueError("upstream")
                reply = json.loads(payload)
                if reply.get("type") != "message" or reply.get("role") != "assistant":
                    raise ValueError("shape")
                stream = text_stream(reply)
                output = stream if data.get("stream") else json.dumps({
                    **{k:reply[k] for k in ("id","type","role","model","usage","stop_reason")},
                    "content":[b for b in reply["content"] if b["type"]=="text"]}).encode()
            except (ValueError,KeyError,TypeError,OSError,http.client.HTTPException) as error:
                diagnostic.append(type(error).__name__+":"+str(error)[:48] if type(error) is ValueError else type(error).__name__)
                return self.send_error(422, "Fixture request refused")
            finally:
                con.close()
            self.send_response(200)
            self.send_header("Content-Type","text/event-stream" if data.get("stream") else "application/json")
            self.send_header("Content-Length",str(len(output)))
            self.end_headers()
            self.wfile.write(output)
    server = ThreadingHTTPServer(("127.0.0.1",0),Handler)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    try:
        yield server.server_port, secret, seen, diagnostic
    finally:
        server.shutdown()
        server.server_close()
