"""Check only the configured Claude provider origin for its corresponding Responses route."""
import argparse
import http.client
import json
from pathlib import Path
from urllib.parse import urlsplit


def probe(settings_file, expected_model):
    settings = json.loads(settings_file.read_text())
    if settings["model"] != expected_model:
        raise RuntimeError("Refusing a different configured model")
    route = settings["env"]
    origin = urlsplit(route["ANTHROPIC_BASE_URL"])
    if not origin.hostname or origin.username or origin.password or origin.query or origin.fragment:
        raise RuntimeError("Expected a single operator endpoint")
    if origin.scheme == "https":
        connection = http.client.HTTPSConnection(origin.hostname, port=origin.port, timeout=35)
    elif origin.scheme == "http" and origin.hostname in ("127.0.0.1", "localhost", "::1"):
        connection = http.client.HTTPConnection(origin.hostname, port=origin.port, timeout=35)
    else:
        raise RuntimeError("Expected HTTPS or loopback")
    prefix = origin.path.rstrip("/")
    path = prefix + ("/responses" if prefix.endswith("/v1") else "/v1/responses")
    token = route.get("ANTHROPIC_AUTH_TOKEN") or route["ANTHROPIC_API_KEY"]
    request = {"model":expected_model,"input":"Return the single word READY.", "max_output_tokens":32,
               "store":False,"tools":[],"stream":False}
    try:
        connection.request("POST", path, body=json.dumps(request).encode(),
                           headers={"Authorization":"Bearer "+token,"Content-Type":"application/json"})
        reply = connection.getresponse()
        body = reply.read(250_000)
        status = reply.status
    finally:
        connection.close()
    try:
        parsed = json.loads(body)
    except (ValueError, UnicodeError):
        parsed = None
    obj = parsed if isinstance(parsed, dict) else {}
    text = [part.get("text", "") for item in obj.get("output", []) if item.get("type") == "message"
            for part in item.get("content", []) if part.get("type") == "output_text"]
    return {"status":status, "json":isinstance(parsed, dict), "responseObject":obj.get("object") == "response",
            "textReturned":bool(text), "echoMatched":any(x.strip() == "READY" for x in text),
            "configuredModel":expected_model, "alternateOriginsTried":0, "alternativePathsTried":0}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--settings", type=Path, required=True)
    p.add_argument("--expected-model", required=True)
    args = p.parse_args()
    print(json.dumps(probe(args.settings, args.expected_model)))
