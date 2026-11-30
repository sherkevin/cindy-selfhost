"""Prove native Codex can run a text turn against the approved, pinned provider."""
import argparse
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
_runner_modules = Path(__file__).resolve().parents[2] / "runner"
if _runner_modules.is_dir():
    sys.path.insert(0, str(_runner_modules))
from model_adapters import approved_route, native_turn, turn_prompt
from text_only_proxy import codex_text_only


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for field in ("dir","binary","settings"):
        p.add_argument("--"+field, required=True, type=Path)
    p.add_argument("--model", required=True)
    args = p.parse_args()
    os.umask(0o077)
    config = {"harness":"codex","binary":str(args.binary.resolve(strict=True)),"role":"Project lead",
              "settings_file":str(args.settings.resolve(strict=True)), "members":{"Review engineer":"synthetic"},
              "instructions":"Return the requested synthetic marker in text and mention Review engineer.",
              "model":args.model, "_guard_key":secrets.token_urlsafe(32)}
    url, keys = approved_route(config)
    key = keys.get("ANTHROPIC_AUTH_TOKEN") or keys["ANTHROPIC_API_KEY"]
    marker = "CODX_" + secrets.token_hex(8).upper()
    with tempfile.TemporaryDirectory(dir=args.dir, prefix="genuine-") as directory:
        with codex_text_only(url, access_key=config["_guard_key"], model=args.model, provider_token=key) as endpoint:
            config["codex_base_url"] = endpoint
            prompt = turn_prompt(config, [], {"authorId":"synthetic","text":"Reply with " + marker})
            sid, reply = native_turn(config, Path(directory).resolve(), None, prompt, lambda:None)
            assert marker in reply["text"] and reply["mentions"] == ["Review engineer"]
    print(json.dumps({"harness":subprocess.check_output([config["binary"],"--version"],text=True).strip(),
                      "model":args.model,"nativeSessionId":sid,"matchedChallenge":True,
                      "mentions":reply["mentions"],"providerResponse":"genuine text","toolCalls":0}))
