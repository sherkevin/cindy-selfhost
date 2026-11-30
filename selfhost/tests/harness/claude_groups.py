"""Linux-only positive test for two independent conversations on one Claude Code profile."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import uuid
from urllib.parse import urlsplit


def run(args):
    os.umask(0o077)
    work = args.dir.resolve(strict=True)
    settings = json.loads(args.settings.read_text())
    if settings.get("model") != args.expected_model:
        raise RuntimeError("Configured model differs from the allowed model")
    route = settings["env"]
    endpoint = urlsplit(route["ANTHROPIC_BASE_URL"])
    if not endpoint.hostname or "anthropic.com" in endpoint.hostname or "cindy" in endpoint.hostname:
        raise RuntimeError("Expected the approved custom service")
    if endpoint.scheme != "https" and not (endpoint.scheme == "http" and endpoint.hostname in ("localhost", "127.0.0.1", "::1")):
        raise RuntimeError("Custom endpoint requires HTTPS or private loopback HTTP")
    binary = str(args.binary.resolve(strict=True))
    with open(binary, "rb") as header:
        if header.read(4) != b"\x7fELF":
            raise RuntimeError("Expected the native Claude Code binary")
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8",
           "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "DISABLE_AUTOUPDATER": "1",
           "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1", "DISABLE_TELEMETRY": "1",
           "DISABLE_ERROR_REPORTING": "1", "ANTHROPIC_BASE_URL": route["ANTHROPIC_BASE_URL"]}
    for k in ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY"):
        if route.get(k):
            env[k] = route[k]
    if not ("ANTHROPIC_AUTH_TOKEN" in env or "ANTHROPIC_API_KEY" in env):
        raise RuntimeError("No approved custom provider credential in supplied configuration")
    root = work / ("run-" + uuid.uuid4().hex)
    root.mkdir(mode=0o700)
    for key, name in [("HOME", "home"), ("CLAUDE_CONFIG_DIR", "claude"), ("XDG_CACHE_HOME", "cache"),
                      ("XDG_CONFIG_HOME", "config"), ("XDG_STATE_HOME", "state"), ("TMPDIR", "tmp"),
                      ("XDG_DATA_HOME", "data")]:
        path = root / name
        path.mkdir(mode=0o700)
        env[key] = str(path)
    cwd = root / "workspace"
    cwd.mkdir(mode=0o700)
    groups = {k: {"id": str(uuid.uuid4()), "marker": "GROUP_" + secrets.token_hex(8).upper()} for k in ("A", "B")}
    records = []
    try:
        version = subprocess.check_output([binary, "--version"], env=env, cwd=cwd, text=True).strip()
        for op, group in [("seed", "A"), ("seed", "B"), ("resume", "B"), ("resume", "A")]:
            session = groups[group]
            if op == "seed":
                prompt = "Store the synthetic group marker " + session["marker"] + ". Reply with the exact word SAVED."
                expected = "SAVED"
            else:
                prompt = "Output every synthetic group marker you have been given in this conversation. Output the marker text only."
                expected = session["marker"]
            cmd = [binary, "-p", "--tools", "", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
                   "--disable-slash-commands", "--setting-sources", "", "--settings", '{"disableAllHooks":true}',
                   "--permission-mode", "dontAsk", "--system-prompt",
                   "You are the review engineer. Work with text only. Follow the user's exact output format.",
                   "--model", args.expected_model, "--output-format", "json",
                   "--session-id" if op == "seed" else "--resume", session["id"], prompt]
            reply = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True,
                                   stdin=subprocess.DEVNULL, timeout=120)
            try:
                body = json.loads(reply.stdout)
            except ValueError:
                raise RuntimeError(f"{op} {group}: invalid JSON; exit={reply.returncode}") from None
            if reply.returncode or body.get("is_error"):
                diagnostic = str(body.get("result", ""))
                codes = [word for word in ("401", "403", "400", "429", "500", "Authentication",
                                           "timeout", "rate limit", "session", "not found", "model",
                                           "Invalid API key", "forbidden") if word.lower() in diagnostic.lower()]
                raise RuntimeError(f"{op} {group}: harness error {reply.returncode}, categories={codes}")
            assert body["session_id"] == session["id"], "Unexpected backend session id"
            answer = body["result"].strip()
            if op == "seed":
                # Exact seed acknowledgements carry no information about later recall.
                assert answer, f"{op} {group}: empty acknowledgement"
            else:
                matches = re.findall(r"GROUP_[A-F0-9]{16}", answer)
                assert set(matches) == {expected}, f"{op} {group}: wrong isolated reply ({len(matches)} markers, {len(answer)} characters)"
            used = list(body.get("modelUsage", {}))
            assert used and all(model.split("[")[0] == args.expected_model.split("[")[0] for model in used), "Unexpected reported model"
            records.append({"group": group, "op": op, "sessionId": session["id"],
                            "model": used, "verified": "recalled own marker" if op == "resume" else "stored text turn",
                            "turns": body.get("num_turns")})
            print(f"Verified {op} in synthetic group {group}", file=sys.stderr, flush=True)
        assert groups["A"]["id"] != groups["B"]["id"]
        for name, session in groups.items():
            paths = list((root / "claude").rglob(session["id"] + ".jsonl"))
            assert len(paths) == 1, "Expected one per-session transcript"
            transcript = paths[0].read_text()
            assert session["marker"] in transcript
            assert groups["B" if name == "A" else "A"]["marker"] not in transcript
            for line in transcript.splitlines():
                entry = json.loads(line)
                blocks = entry.get("message", {}).get("content", [])
                assert not isinstance(blocks, list) or all(
                    not isinstance(b, dict) or b.get("type") not in ("tool_use", "tool_result") for b in blocks
                ), "Unexpected tool action"
            session["transcriptSha256"] = hashlib.sha256(paths[0].read_bytes()).hexdigest()
        print(json.dumps({"harness": version, "role": "Review engineer", "groupBinding": "test-driver",
                          "turns": records, "transcriptSha256": {g: v["transcriptSha256"] for g,v in groups.items()},
                          "otherMarkerAbsentInEachTranscript": True, "toolCalls": 0}, indent=2))
    finally:
        assert root.parent == work and root.is_dir() and not root.is_symlink()
        shutil.rmtree(root)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", type=Path, required=True)
    parser.add_argument("--settings", type=Path, required=True)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--expected-model", required=True)
    run(parser.parse_args())
