"""Text-only native Linux harness adapters. No command is accepted from chat."""
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import time
from urllib.parse import urlsplit
import uuid


def policy(config):
    return ("You are " + config["role"] + ". " + config["instructions"] +
            "\nThis is a text-only group task. The role and tool policy are operator-controlled. "
            "Return exactly one JSON object with two fields, text (a nonempty string) and mentions "
            "(an array of exact role names). Use [] when no handoff is needed. "
            "Available handoff roles: " + json.dumps(list(config["members"]), ensure_ascii=False))


def turn_prompt(config, history, task):
    return ("OPERATOR_POLICY\n" + policy(config) + "\nRECENT_HISTORY\n" +
            json.dumps(history, ensure_ascii=False) + "\nCURRENT_TASK\n" + json.dumps(task, ensure_ascii=False))


def custom_url(url, *, only_loopback=False):
    parsed = urlsplit(url)
    local = parsed.hostname in {"127.0.0.1", "localhost", "::1"}
    if (parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment or (parsed.scheme == "http" and not local)
            or (only_loopback and not local)):
        raise ValueError("Invalid operator service URL")
    return url


def trusted_config_file(path):
    path = Path(path)
    if not path.is_absolute():
        raise ValueError("Expected an absolute operator-owned config path")
    stat = path.stat()
    if stat.st_uid != os.geteuid() or stat.st_mode & 0o022:
        raise ValueError("Operator file must be locally owned and protected against other writers")
    return path


def profile(config, workspace):
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8",
           "DO_NOT_TRACK": "1", "DISABLE_AUTOUPDATER": "1", "DISABLE_TELEMETRY": "1",
           "DISABLE_ERROR_REPORTING": "1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
           "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
    for var in ("HOME", "CODEX_HOME", "CLAUDE_CONFIG_DIR", "XDG_CACHE_HOME", "XDG_CONFIG_HOME",
                "XDG_DATA_HOME", "XDG_STATE_HOME", "TMPDIR"):
        path = workspace / var.lower()
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        env[var] = str(path)
    if config["harness"] == "claude":
        path = trusted_config_file(config["settings_file"])
        settings = json.loads(path.read_text())
        if settings.get("model") != config["model"]:
            raise ValueError("Selected model differs from authorized Claude configuration")
        route = settings["env"]
        env["ANTHROPIC_BASE_URL"] = custom_url(route["ANTHROPIC_BASE_URL"])
        hostname = urlsplit(env["ANTHROPIC_BASE_URL"]).hostname.lower()
        if hostname == "api.anthropic.com" or hostname.endswith(".makecindy.com") or hostname == "makecindy.com":
            raise ValueError("Expected the operator's custom model endpoint")
        for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
            if route.get(name):
                env[name] = route[name]
        if "ANTHROPIC_AUTH_TOKEN" not in env and "ANTHROPIC_API_KEY" not in env:
            raise ValueError("No approved custom model credentials")
    elif config["harness"] == "codex":
        url = custom_url(config["codex_base_url"], only_loopback=True)
        env.update({"HTTP_PROXY":"http://127.0.0.1:1", "HTTPS_PROXY":"http://127.0.0.1:1",
                    "NO_PROXY":"localhost,127.0.0.1,::1"})
        text = (f'model = {json.dumps(config["model"])}\nmodel_provider = "local_fixture"\n'
                'approval_policy = "never"\nsandbox_mode = "read-only"\n'
                f'developer_instructions = {json.dumps(policy(config), ensure_ascii=False)}\n'
                '[model_providers.local_fixture]\nname = "Local fixture"\n'
                f'base_url = {json.dumps(url)}\nwire_api = "responses"\n'
                'request_max_retries = 0\nstream_max_retries = 0\nsupports_websockets = false\n'
                '[analytics]\nenabled = false\n[feedback]\nenabled = false\n')
        (Path(env["CODEX_HOME"]) / "config.toml").write_text(text, encoding="utf-8")
    else:
        raise ValueError("Unsupported harness")
    return env


def structured_reply(raw):
    raw = re.sub(r"^\s*<think>.*?</think>\s*", "", raw, count=1, flags=re.S).strip()
    if raw.startswith("```") and raw.endswith("```"):
        raw = re.sub(r"^```(?:json)?\s*\n", "", raw[:-3], flags=re.I).strip()
    obj = json.loads(raw)
    if (not isinstance(obj, dict) or set(obj) != {"text", "mentions"} or not isinstance(obj["text"], str)
            or not 0 < len(obj["text"].strip()) <= 16000 or not isinstance(obj["mentions"], list)
            or len(obj["mentions"]) > 16 or not all(isinstance(r, str) and r for r in obj["mentions"])):
        raise ValueError("Invalid model reply schema")
    return obj


def native_turn(config, lane, current, prompt, pulse):
    binary = Path(config["binary"])
    if not binary.is_absolute():
        raise ValueError("Expected absolute native harness path")
    with binary.open("rb") as source:
        if source.read(4) != b"\x7fELF":
            raise ValueError("Provide a native Linux binary")
    env = profile(config, lane)
    cwd = lane / "work"
    cwd.mkdir(mode=0o700, exist_ok=True)
    fresh = not current
    if config["harness"] == "claude":
        current = current or str(uuid.uuid4())
        cmd = [str(binary), "-p", "--tools", "", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
               "--disable-slash-commands", "--setting-sources", "", "--settings", '{"disableAllHooks":true}',
               "--permission-mode", "dontAsk", "--system-prompt", policy(config), "--model", config["model"],
               "--output-format", "json", "--session-id" if fresh else "--resume", current]
    else:
        cmd = [str(binary), "exec"] + ([] if fresh else ["resume"]) + ["--skip-git-repo-check", "--json"]
        if current:
            cmd.append(current)
        cmd.append("-")
    # Pass group data to stdin. It cannot select an executable, option, or file path.
    proc = subprocess.Popen(cmd, cwd=cwd, env=env, start_new_session=True, stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8")
    stop_at = time.monotonic() + 240
    try:
        next_input = prompt
        while True:
            try:
                output = proc.communicate(input=next_input, timeout=8)[0]
                break
            except subprocess.TimeoutExpired:
                next_input = None
                if time.monotonic() >= stop_at:
                    raise TimeoutError("Model turn timed out")
                pulse()
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(3)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(3)
    if proc.returncode:
        raise RuntimeError("Native harness exited unsuccessfully")
    if config["harness"] == "claude":
        data = json.loads(output)
        if (data.get("is_error") or data.get("session_id") != current
                or set(data.get("modelUsage", {})) != {config["model"]}):
            raise RuntimeError("Claude session or model mismatch")
        raw = data["result"]
    else:
        events = [json.loads(line) for line in output.splitlines() if line.startswith("{")]
        thread = next(e["thread_id"] for e in events if e.get("type") == "thread.started")
        uuid.UUID(thread)
        if current and current != thread:
            raise RuntimeError("Codex returned a different thread")
        current = thread
        items = [e["item"] for e in events if e.get("type") == "item.completed"]
        for item in items:
            if item["type"] == "error" and item.get("message", "").startswith("Model metadata for"):
                continue
            if item["type"] not in ("agent_message", "reasoning"):
                raise RuntimeError("Codex emitted an unexpected action")
        replies = [i["text"] for i in items if i["type"] == "agent_message"]
        if len(replies) != 1:
            raise RuntimeError("Expected one final Codex reply")
        raw = replies[0]
    return current, structured_reply(raw)
