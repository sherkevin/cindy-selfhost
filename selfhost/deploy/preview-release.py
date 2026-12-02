#!/usr/bin/env python3
"""Isolated local preview for the self-hosted Cindy backend.

The preview owns one directory outside the repository.  It starts the existing
``selfhost/chat/server.py`` on the loopback interface, keeps its SQLite database
and logs there, and never points a client at an upstream Cindy service.

Commands::

    init     create the profile and one explicit account
    start    start the backend and wait until it answers
    status   process and HTTP health
    stop     terminate the process started from this profile
    restart  stop, then start again
    logs     tail the preview log
    smoke    create a group, post a message and run one synthetic task turn

Only the Python standard library is used here.  The backend itself is started
with a Python interpreter that can import aiohttp and PyJWT; see ``--python``.
"""
import argparse
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SERVER = ROOT / "selfhost" / "chat" / "server.py"
UI_SERVER = ROOT / "selfhost" / "deploy" / "preview-ui-server.mjs"
UI_PAGE = ROOT / "selfhost" / "deploy" / "preview-ui.html"
WEB_ADAPTER = ROOT / "apps" / "host" / "src" / "selfhost-web-groups.mjs"
PREVIEW_AGENT = ROOT / "selfhost" / "runner" / "preview_agent.py"
PREVIEW_PROVISION = ROOT / "selfhost" / "deploy" / "preview_provision.py"
REAL_MODEL = "tencent-cloud/deepseek-v4.1-flash-1017[1m]"
REAL_INSTRUCTIONS = (
    "Follow CURRENT_TASK exactly. Return exactly one JSON object with two fields: "
    "text (the requested answer text) and mentions (an empty array). "
    "Do not add any other field, Markdown fence, or extra text."
)
DEFAULT_PORT = 3018
HOME_ENV = "CINDY_PREVIEW_HOME"
PYTHON_ENV = "CINDY_PREVIEW_PYTHON"
NODE_ENV = "CINDY_PREVIEW_NODE"
CLAUDE_ENV = "CINDY_PREVIEW_CLAUDE"
LOOPBACK = "127.0.0.1"
SCHEMA = 1


class PreviewError(Exception):
    """A failure explained for the operator; no credentials are included."""


def now():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def home_path(value):
    if value:
        return Path(value).expanduser().resolve()
    env = os.environ.get(HOME_ENV)
    if env:
        return Path(env).expanduser().resolve()
    base = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
    return (base / "cindy-selfhost-preview").resolve()


def config_path(home):
    return home / "config.json"


def account_path(home):
    return home / "account.json"


def run_path(home):
    return home / "run.json"


def smoke_path(home):
    return home / "smoke.json"


def database_path(home):
    return home / "data" / "preview.sqlite"


def log_path(home):
    return home / "logs" / "server.log"


def ui_log_path(home):
    return home / "logs" / "ui.log"


def ui_code_path(home):
    return home / "ui-code"


def runner_dir(home):
    return home / "runner"


def runner_config_path(home):
    return runner_dir(home) / "runner.json"


def runner_settings_path(home):
    return runner_dir(home) / "model-settings.json"


def runner_manager_token_path(home):
    return runner_dir(home) / "manager.token"


def runner_token_path(home):
    return runner_dir(home) / "runner.token"


def runner_state_path(home):
    return runner_dir(home) / "state"


def runner_provision_path(home):
    return runner_dir(home) / "provision.json"


def runner_ui_state_path(home):
    return runner_dir(home) / "ui-real.json"


def runner_log_path(home):
    return home / "logs" / "runner.log"


def runner_receipt_path(home):
    return home / "logs" / "runner-receipt.jsonl"


def read_json(path, default=None):
    try:
        with path.open("r", encoding="utf-8") as stream:
            return json.load(stream)
    except FileNotFoundError:
        return default


def write_json(path, value, mode=0o600):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Write beside the destination and replace, so a crash cannot leave half a file.
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2, sort_keys=True)
            stream.write("\n")
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def ensure_private(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path, 0o700)


def write_private_text(path, text):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        stream.write(text)
    os.chmod(path, 0o600)


def find_free_port(preferred, avoid=()):
    for port in range(preferred, min(preferred + 50, 65536)):
        if port not in avoid and port_free(port):
            return port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((LOOPBACK, 0))
        return sock.getsockname()[1]


def tail(path, limit=40):
    try:
        with path.open("rb") as stream:
            stream.seek(0, os.SEEK_END)
            size = stream.tell()
            stream.seek(max(0, size - 64 * 1024))
            data = stream.read().decode("utf-8", "replace")
    except FileNotFoundError:
        return []
    lines = data.splitlines()
    return lines[-limit:]


def port_free(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        # A recently stopped preview can leave TIME_WAIT entries; those do not mean
        # another listener owns the port.
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((LOOPBACK, port))
        except OSError:
            return False
    return True


def port_listening(port, timeout=0.4):
    try:
        with socket.create_connection((LOOPBACK, port), timeout=timeout):
            return True
    except OSError:
        return False


def _python_candidates(explicit):
    if explicit:
        yield explicit, True
        return
    env = os.environ.get(PYTHON_ENV)
    if env:
        yield env, True
    for name in ("python", "python3"):
        path = ROOT / ".venv" / ("Scripts/" + name + ".exe" if os.name == "nt" else "bin/" + name)
        if path.exists():
            yield str(path), False
    yield sys.executable, False


def backend_python(explicit):
    tried = []
    for candidate, required in _python_candidates(explicit):
        try:
            probe = subprocess.run(
                [candidate, "-c", "import aiohttp, jwt"],
                capture_output=True, text=True, timeout=20,
            )
        except (OSError, subprocess.SubprocessError) as error:
            tried.append(f"{candidate}: {type(error).__name__}")
            if required:
                raise PreviewError(f"无法运行 {candidate}: {type(error).__name__}") from error
            continue
        if probe.returncode == 0:
            return candidate
        tried.append(f"{candidate}: 缺少 aiohttp 或 PyJWT")
        if required:
            raise PreviewError(
                f"{candidate} 缺少后端依赖；先安装 selfhost/chat/requirements.txt，"
                "或用 --python 指向已装依赖的解释器"
            )
    raise PreviewError(
        "找不到装有 aiohttp 和 PyJWT 的 Python。创建虚拟环境并安装："
        " python3 -m venv .venv && . .venv/bin/activate &&"
        " python -m pip install -r selfhost/chat/requirements.txt"
        + (f"（已尝试：{'; '.join(tried)}）" if tried else "")
    )


def admin_env():
    env = {key: os.environ[key] for key in ("PATH", "HOME", "LANG", "LC_ALL", "TZ", "TMPDIR",
                                            "SYSTEMROOT", "COMSPEC") if key in os.environ}
    env.update(PYTHONUNBUFFERED="1", PYTHONDONTWRITEBYTECODE="1")
    return env


def _node_candidates(explicit):
    if explicit:
        yield explicit, True
        return
    env = os.environ.get(NODE_ENV)
    if env:
        yield env, True
    found = shutil.which("node")
    if found:
        yield found, False
    yield "node", False


def node_binary(explicit):
    """Find Node 18+ (fetch and global crypto.randomUUID). None means unavailable."""
    for candidate, required in _node_candidates(explicit):
        try:
            probe = subprocess.run([candidate, "--version"], capture_output=True, text=True, timeout=15)
        except (OSError, subprocess.SubprocessError) as error:
            if required:
                raise PreviewError(f"无法运行 Node（{candidate}）：{type(error).__name__}") from error
            continue
        if probe.returncode != 0:
            if required:
                raise PreviewError(f"Node 不可用：{candidate}")
            continue
        version = probe.stdout.strip().lstrip("v").split(".")
        try:
            major = int(version[0])
        except (ValueError, IndexError):
            major = 0
        if major >= 18:
            return candidate
        if required:
            raise PreviewError(f"需要 Node 18 或更新版本，当前：{probe.stdout.strip()}")
    return None


def node_env():
    env = {key: os.environ[key] for key in ("PATH", "HOME", "LANG", "LC_ALL", "TZ", "TMPDIR",
                                            "SYSTEMROOT", "COMSPEC") if key in os.environ}
    env.update(NODE_NO_WARNINGS="1")
    return env


def claude_binary(explicit):
    candidate = explicit or os.environ.get(CLAUDE_ENV) or shutil.which("claude")
    if not candidate:
        raise PreviewError(
            "真实模式找不到原生 Claude Code；安装后用 --claude 指定，"
            f"或设置 {CLAUDE_ENV}"
        )
    path = Path(candidate).expanduser()
    if not path.is_file():
        raise PreviewError(f"Claude Code 可执行文件不存在：{path}")
    return str(path.resolve())


def real_model_environment():
    """Read the operator-approved gateway from the environment, never print it."""
    base = os.environ.get("ANTHROPIC_BASE_URL", "").strip()
    token = os.environ.get("ANTHROPIC_AUTH_TOKEN", "").strip()
    key = "ANTHROPIC_AUTH_TOKEN"
    if not token:
        token = os.environ.get("ANTHROPIC_API_KEY", "").strip()
        key = "ANTHROPIC_API_KEY"
    if not base or not token:
        raise PreviewError(
            "真实模式需要预配置的 ANTHROPIC_BASE_URL 和 "
            "ANTHROPIC_AUTH_TOKEN（或 ANTHROPIC_API_KEY）；不会把这些值写入输出"
        )
    parsed = urllib.parse.urlsplit(base)
    local = parsed.hostname in ("127.0.0.1", "localhost", "::1")
    if (parsed.scheme not in ("http", "https") or not parsed.hostname
            or parsed.username or parsed.password or parsed.query or parsed.fragment
            or (parsed.scheme == "http" and not local)):
        raise PreviewError("ANTHROPIC_BASE_URL 必须是 HTTPS，或回环 HTTP")
    return {"ANTHROPIC_BASE_URL": base, key: token}


def runner_env():
    env = {key: os.environ[key] for key in ("PATH", "HOME", "LANG", "LC_ALL", "TZ", "TMPDIR",
                                            "SYSTEMROOT", "COMSPEC") if key in os.environ}
    env.update(PYTHONUNBUFFERED="1", PYTHONDONTWRITEBYTECODE="1")
    # The native child receives the operator route from the private settings file,
    # not from this process environment.
    return env


def runner_process_state(pid, home):
    return process_state(pid, [str(PREVIEW_AGENT), "--config",
                               str(runner_config_path(home)), "--state",
                               str(runner_state_path(home))])


def runner_status(record, home):
    runner = record.get("runner") if isinstance(record, dict) else None
    if not runner:
        return {"enabled": False, "running": False}
    state = runner_process_state(runner.get("pid"), home)
    return {"enabled": True, "running": state == "verified", "state": state,
            "pid": runner.get("pid"), "log": runner.get("log"),
            "stateDir": runner.get("stateDir"), "model": runner.get("model"),
            "role": runner.get("role"), "harness": runner.get("harness"),
            "receipt": runner.get("receipt")}


def check_runner(home, python):
    command = [python, str(PREVIEW_AGENT),
               "--config", str(runner_config_path(home)),
               "--token-file", str(runner_token_path(home)),
               "--state", str(runner_state_path(home)), "--check"]
    result = subprocess.run(command, cwd=str(ROOT), env=runner_env(),
                            capture_output=True, text=True, timeout=60)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().splitlines()
        raise PreviewError("真实 runner 配置检查失败：" +
                           (" / ".join(detail[-5:]) if detail else
                            f"退出码 {result.returncode}"))
    try:
        return json.loads(result.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError) as error:
        raise PreviewError("真实 runner 检查没有返回 JSON") from error


def provision_real(home, python, owner, partner_name, project_name, claude, port):
    ensure_private(runner_dir(home))
    ensure_private(runner_state_path(home))
    environment = real_model_environment()
    # Literal operator credentials stay in one 0600 file; they never enter the
    # runner config, the API, the browser, command lines or output.
    write_json(runner_settings_path(home),
               {"model": REAL_MODEL, "env": environment})
    command = [python, str(PREVIEW_PROVISION),
               "--db", str(database_path(home)),
               "--owner", owner,
               "--partner-name", partner_name,
               "--project-name", project_name,
               "--manager-token-file", str(runner_manager_token_path(home)),
               "--runner-token-file", str(runner_token_path(home)),
               "--out", str(runner_provision_path(home))]
    result = subprocess.run(command, cwd=str(ROOT), env=admin_env(),
                            capture_output=True, text=True, timeout=120)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().splitlines()
        raise PreviewError("真实项目创建失败：" +
                           (" / ".join(detail[-5:]) if detail else
                            f"退出码 {result.returncode}"))
    try:
        provisioned = json.loads(result.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError) as error:
        raise PreviewError("真实项目创建没有返回 JSON") from error
    config = {
        "base_url": f"http://{LOOPBACK}:{port}",
        "actor_id": provisioned["partnerId"],
        "role": partner_name,
        "harness": "claude",
        "binary": claude,
        "model": REAL_MODEL,
        "settings_file": str(runner_settings_path(home)),
        "instructions": REAL_INSTRUCTIONS,
        "members": {},
        "project_files": False,
    }
    write_json(runner_config_path(home), config)
    check = check_runner(home, python)
    real = {
        "enabled": True,
        "projectId": provisioned["projectId"],
        "projectName": provisioned["projectName"],
        "publisherId": provisioned.get("publisherId"),
        "partnerId": provisioned["partnerId"],
        "partnerName": provisioned["partnerName"],
        "model": REAL_MODEL,
        "claude": claude,
        "runnerConfig": str(runner_config_path(home)),
        "managerTokenFile": str(runner_manager_token_path(home)),
        "runnerTokenFile": str(runner_token_path(home)),
        "settingsFile": str(runner_settings_path(home)),
        "stateDir": str(runner_state_path(home)),
        "receipt": str(runner_receipt_path(home)),
        "check": check,
    }
    # The Node shell reads only this credential-free reference; the manager token
    # stays in its own 0600 file.
    write_json(runner_ui_state_path(home), {
        "mode": "real",
        "projectId": real["projectId"],
        "projectName": real["projectName"],
        "publisherId": real["publisherId"],
        "partnerId": real["partnerId"],
        "partnerName": real["partnerName"],
        "model": real["model"],
        "managerTokenFile": real["managerTokenFile"],
    })
    return real


def start_runner(home, python, real):
    if not real:
        return None
    for path in (PREVIEW_AGENT, runner_config_path(home), runner_token_path(home),
                 runner_settings_path(home), Path(real["claude"])):
        if not path.is_file():
            raise PreviewError(f"真实 runner 缺少文件：{path}")
    ensure_private(runner_state_path(home))
    check_runner(home, python)
    log = runner_log_path(home)
    with log.open("a", encoding="utf-8") as stream:
        os.chmod(log, 0o600)
        stream.write(f"\n=== preview runner start {now()} model={REAL_MODEL} ===\n")
        stream.flush()
        child = subprocess.Popen(
            [python, str(PREVIEW_AGENT),
             "--config", str(runner_config_path(home)),
             "--token-file", str(runner_token_path(home)),
             "--state", str(runner_state_path(home)),
             "--receipt", str(runner_receipt_path(home))],
            cwd=str(ROOT), env=runner_env(), stdin=subprocess.DEVNULL,
            stdout=stream, stderr=subprocess.STDOUT,
            start_new_session=(os.name != "nt"), close_fds=True,
        )
    time.sleep(0.3)
    if child.poll() is not None:
        raise PreviewError("真实 runner 启动后立即退出。日志末尾：\n" +
                           "\n".join(tail(log, 20)))
    return {"pid": child.pid, "log": str(log), "stateDir": str(runner_state_path(home)),
            "config": str(runner_config_path(home)), "tokenFile": str(runner_token_path(home)),
            "receipt": str(runner_receipt_path(home)), "model": REAL_MODEL,
            "role": real["partnerName"], "harness": "claude",
            "startedAt": now()}


def backend_env(config):
    env = {key: os.environ[key] for key in ("PATH", "HOME", "LANG", "LC_ALL", "TZ", "TMPDIR",
                                            "SYSTEMROOT", "COMSPEC") if key in os.environ}
    env.update(PYTHONUNBUFFERED="1", PYTHONDONTWRITEBYTECODE="1")
    env["OPEN_CINDY_AUTH_REGION"] = config["region"]
    env["OPEN_CINDY_EMAIL_SIGNUP"] = "0"
    # Never inherit SMTP settings from the operator shell, even for an `init --email`
    # account: a preview must not deliver real mail or use production credentials.
    # Email registration remains an account contract; the local bootstrap account and
    # the browser pairing code are the preview's actual sign-in paths.
    for key in [key for key in os.environ if key.startswith("OPEN_CINDY_SMTP_")]:
        env.pop(key, None)
    features = config.get("features", {})
    if features.get("singleSpeaker"):
        env["AINDY_SINGLE_SPEAKER"] = "1"
    if features.get("groupAssistant"):
        env["AINDY_GROUP_ASSISTANT"] = "1"
    if features.get("groupAssistantDevice"):
        env["AINDY_GROUP_ASSISTANT_DEVICE"] = "1"
    return env


def server_command(python, home, port):
    return [python, str(SERVER), "--db", str(database_path(home)),
            "serve", "--port", str(port)]


def is_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def process_cmdline(pid):
    """Read the process command line; /proc first, then ps on systems without it."""
    try:
        return (Path("/proc") / str(pid) / "cmdline").read_bytes()
    except FileNotFoundError:
        ps = shutil.which("ps")
        if ps:
            probe = subprocess.run([ps, "-p", str(pid), "-o", "command="],
                                   capture_output=True, text=True, timeout=5)
            if probe.returncode == 0 and probe.stdout.strip():
                return probe.stdout.encode("utf-8", "replace")
        raise


def process_state(pid, expected):
    """Classify a recorded pid without ever treating an unverifiable pid as ours.

    ``dead`` may be cleaned up. ``verified`` may be stopped. ``unverified`` means
    the process is alive but /proc (or ps) cannot prove it is the process this
    record names; the caller must not signal it or remove its record.
    """
    if not is_alive(pid):
        return "dead"
    try:
        raw = process_cmdline(pid).decode("utf-8", "replace")
    except OSError:
        return "unverified"
    return "verified" if all(item in raw for item in expected) else "unverified"


def database_process_state(pid, home):
    return process_state(pid, [str(SERVER), str(database_path(home))])


def process_matches(pid, home):
    """Only trust run.json when /proc proves this is the server for our database."""
    return database_process_state(pid, home) == "verified"


def ui_process_state(pid, ui_port):
    return process_state(pid, [str(UI_SERVER), "--port", str(ui_port)])


def record_state(home):
    record = read_json(run_path(home))
    if not record:
        return None, None
    return record, database_process_state(record.get("pid"), home)


def running(home):
    record, state = record_state(home)
    return record if state == "verified" else None


def http_json(base, path, *, method="GET", body=None, token=None, actor=None, timeout=3):
    headers = {"Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    if actor:
        headers["X-Chat-Actor"] = actor
    request = urllib.request.Request(base.rstrip("/") + path, data=data, headers=headers,
                                     method=method)
    # Ignore HTTP(S)_PROXY from the operator shell: a preview talks to loopback only.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        payload = error.read().decode("utf-8", "replace")
        try:
            return error.code, json.loads(payload)
        except ValueError:
            return error.code, {"raw": payload[:500]}
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise PreviewError(f"无法访问 {base}{path}（{type(error).__name__}）") from error


def health(base, limit=25.0, interval=0.2):
    """Wait until the auth provider endpoint answers; return its body."""
    deadline = time.monotonic() + limit
    last = None
    while time.monotonic() < deadline:
        try:
            status, payload = http_json(base, "/api/auth/providers", timeout=1)
            if status == 200:
                return payload
            last = f"HTTP {status}"
        except PreviewError as error:
            last = str(error)
        time.sleep(interval)
    raise PreviewError(f"服务在 {limit:g} 秒内未就绪（{last or '无响应'}）")


def authenticated_me(base, token):
    status, payload = http_json(base, "/v1/me", token=token)
    if status != 200:
        raise PreviewError(f"/v1/me 返回 HTTP {status}")
    return payload


def ui_health(base, timeout=2):
    try:
        status, payload = http_json(base, "/api/health", timeout=timeout)
    except PreviewError:
        return False
    return status == 200 and isinstance(payload, dict) and payload.get("ok") is True


def ui_status(record):
    ui = record.get("ui") if isinstance(record, dict) else None
    if not ui or not ui.get("enabled"):
        return {"enabled": False, "running": False, "fallback": False,
                "reason": (ui or {}).get("reason")}
    state = ui_process_state(ui.get("pid"), ui.get("port"))
    result = {"enabled": True, "running": state == "verified", "state": state,
              "pid": ui.get("pid"), "port": ui.get("port"), "url": ui.get("baseUrl"),
              "healthy": state == "verified" and ui_health(ui.get("baseUrl"), timeout=1),
              "fallback": True, "adapter": ui.get("adapter"),
              "pairingCodeFile": ui.get("pairingCodeFile")}
    if state == "unverified":
        result["error"] = "cannot verify the recorded UI process; it will not be signalled"
    return result


def start_ui(home, config, base, record, args):
    """Start the fallback browser shell, or explain why it is unavailable."""
    explicit = getattr(args, "ui", None) is True
    node = node_binary(getattr(args, "node", None) or config.get("node"))
    if not node:
        if explicit:
            raise PreviewError(
                "找不到 Node 18 或更新版本；安装 Node 或设置 CINDY_PREVIEW_NODE，"
                "或用 --no-ui 只启动后端"
            )
        return {"enabled": False, "running": False, "fallback": False,
                "reason": "未找到 Node 18+；只启动了后端。用 --no-ui 可显式关闭界面尝试。"}
    for path, label in ((UI_SERVER, "preview-ui-server.mjs"), (UI_PAGE, "preview-ui.html"),
                        (WEB_ADAPTER, "selfhost-web-groups.mjs")):
        if not path.is_file():
            raise PreviewError(f"缺少浏览器后备界面文件：{path}（{label}）")
    backend_port = int(record["port"])
    ui_port = getattr(args, "ui_port", None) or config.get("uiPort") or backend_port + 1
    if not 1 <= int(ui_port) <= 65535:
        raise PreviewError("--ui-port 必须是 1 到 65535")
    ui_port = int(ui_port)
    if ui_port == backend_port:
        raise PreviewError("--ui-port 不能与后端端口相同")
    if not port_free(ui_port):
        raise PreviewError(f"界面端口 {ui_port} 已被占用；用 --ui-port 换一个回环端口")
    code = secrets.token_urlsafe(12)
    write_private_text(ui_code_path(home), code + "\n")
    log = ui_log_path(home)
    command = [node, str(UI_SERVER), "--base", base, "--port", str(ui_port),
               "--account-file", str(account_path(home)),
               "--code-file", str(ui_code_path(home))]
    if config.get("real"):
        command += ["--real-file", str(runner_ui_state_path(home))]
    with log.open("a", encoding="utf-8") as stream:
        os.chmod(log, 0o600)
        stream.write(f"\n=== preview ui start {now()} port={ui_port} ===\n")
        stream.flush()
        child = subprocess.Popen(
            command, cwd=str(ROOT), env=node_env(), stdin=subprocess.DEVNULL,
            stdout=stream, stderr=subprocess.STDOUT,
            start_new_session=(os.name != "nt"), close_fds=True,
        )
    ui = {"enabled": True, "running": True, "pid": child.pid, "port": ui_port,
          "baseUrl": f"http://{LOOPBACK}:{ui_port}", "log": str(log),
          "pairingCodeFile": str(ui_code_path(home)), "startedAt": now(),
          "fallback": True, "adapter": str(WEB_ADAPTER)}
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        if child.poll() is not None:
            break
        if ui_health(ui["baseUrl"], timeout=1):
            ui["healthy"] = True
            return ui
        time.sleep(0.15)
    exit_code = child.poll()
    if is_alive(child.pid):
        stop_process(child.pid, 5)
    ui_code_path(home).unlink(missing_ok=True)
    detail = "" if exit_code is None else f"（退出码 {exit_code}）"
    raise PreviewError("浏览器界面启动失败" + detail + "。日志末尾：\n" + "\n".join(tail(log, 20)))


def load_config(home):
    config = read_json(config_path(home))
    if not config:
        raise PreviewError(
            f"预览目录尚未初始化：{home}\n先运行 init --name \"你的名字\""
        )
    return config


def load_account(home):
    account = read_json(account_path(home))
    if not account:
        raise PreviewError(
            f"预览目录没有账号文件：{account_path(home)}\n先运行 init --name \"你的名字\""
        )
    return account


def account_summary(home, config):
    account = read_json(account_path(home)) or {}
    return {"kind": account.get("kind"), "actorId": account.get("actorId"),
            "name": account.get("name", config.get("accountName")),
            "email": account.get("email")}


def web_ui_state():
    path = ROOT / "apps" / "desktop" / ".vite" / "renderer" / "main_window" / "index.html"
    present = path.is_file()
    return {"builder": "original Cindy renderer", "rendererPresent": present,
            "launchableByThisPreview": False,
            "path": str(path) if present else None,
            "reason": None if present else
            "未构建原版 renderer；预览只提供自建后端 HTTP/WS 接口",
            "note": "本预览只启动后端；原版 Host/Web 还需完整 monorepo 构建和 HTTPS 入口"}


def emit(value, as_json=True, human=None):
    if as_json:
        print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))
    elif human:
        for line in human:
            print(line)


def command_init(args):
    home = home_path(args.data_dir)
    if config_path(home).exists():
        raise PreviewError(f"预览目录已经初始化：{home}\n不会覆盖现有数据库；请换一个 --data-dir")
    if args.group_assistant_device and not args.group_assistant:
        raise PreviewError("--group-assistant-device 需要同时使用 --group-assistant")
    port = args.port
    if not 1 <= port <= 65535:
        raise PreviewError("--port 必须是 1 到 65535")
    if not port_free(port):
        raise PreviewError(f"端口 {port} 已被占用；请用 --port 选择另一个回环端口")
    if not SERVER.is_file():
        raise PreviewError(f"找不到后端入口：{SERVER}")

    if args.real:
        if args.email:
            raise PreviewError("真实模式需要本地 bootstrap 账号；不要同时使用 --email")
        if args.no_ui:
            raise PreviewError("真实模式面向浏览器预览；不要同时使用 --no-ui")
        if not node_binary(args.node):
            raise PreviewError("真实模式需要 Node 18+ 来启动浏览器界面；安装 Node 或用 --node 指定")
        claude = claude_binary(args.claude)
        real_model_environment()  # validate names/shape before creating the account
    else:
        claude = None

    python = backend_python(args.python)
    ensure_private(home)
    ensure_private(home / "data")
    ensure_private(home / "logs")
    db = database_path(home)

    command = [python, str(SERVER), "--db", str(db)]
    if args.email:
        command += ["init-email", args.email, args.name]
    else:
        command += ["init-user", args.name]
    result = subprocess.run(command, cwd=str(SERVER.parent), env=admin_env(),
                            capture_output=True, text=True, timeout=120)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().splitlines()
        raise PreviewError("创建账号失败：" + (" / ".join(detail[-3:]) if detail else
                                             f"退出码 {result.returncode}"))
    try:
        created = json.loads(result.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError) as error:
        raise PreviewError("创建账号时没有收到预期的 JSON") from error
    actor = created.get("actorId")
    if not actor:
        raise PreviewError("创建账号时没有返回 actorId")

    account = {"schemaVersion": SCHEMA, "kind": "email" if args.email else "bootstrap",
               "actorId": actor, "name": args.name,
               "email": args.email, "createdAt": now()}
    if not args.email:
        token = created.get("token")
        if not token:
            raise PreviewError("init-user 没有返回本地令牌")
        # The token stays in a 0600 file; it is never printed by this tool.
        account["token"] = token
    write_json(account_path(home), account)

    features = {"singleSpeaker": args.single_speaker,
                "groupAssistant": args.group_assistant,
                "groupAssistantDevice": args.group_assistant_device}
    ui_enabled = not args.no_ui
    ui_port = None
    node = None
    ui_note = None
    if args.email and ui_enabled:
        # The fallback page pairs with the local bootstrap token; an email account
        # deliberately has none because the preview never receives SMTP settings.
        ui_enabled = False
        ui_note = "邮箱账号没有本地 bootstrap 令牌，最小界面登录不可用；只启动后端"
    if ui_enabled:
        ui_port = args.ui_port or find_free_port(port + 1, avoid={port})
        if not 1 <= ui_port <= 65535:
            raise PreviewError("--ui-port 必须是 1 到 65535")
        if ui_port == port:
            raise PreviewError("--ui-port 不能与后端端口相同")
        if not port_free(ui_port):
            raise PreviewError(f"界面端口 {ui_port} 已被占用；用 --ui-port 换一个回环端口")
        node = node_binary(args.node)
    real = None
    if args.real:
        real = provision_real(home, python, actor, args.partner_name, args.project_name,
                              claude, port)
    config = {"schemaVersion": SCHEMA, "createdAt": now(), "port": port,
              "baseUrl": f"http://{LOOPBACK}:{port}", "region": args.region,
              "emailSignin": bool(args.email), "features": features,
              "python": python, "node": node, "uiEnabled": ui_enabled,
              "uiPort": ui_port, "accountName": args.name, "profile": str(home),
              "database": str(db), "log": str(log_path(home)), "real": real}
    write_json(config_path(home), config)
    real_payload = None
    if real:
        real_payload = {key: real.get(key) for key in
                        ("enabled", "projectId", "projectName", "partnerId", "partnerName",
                         "model", "claude", "runnerConfig", "stateDir", "receipt", "check")
                        if real.get(key) is not None}
    payload = {"ok": True, "profile": str(home), "database": str(db),
               "baseUrl": config["baseUrl"], "port": port, "region": args.region,
               "account": {"kind": account["kind"], "actorId": actor, "name": args.name,
                           "email": args.email},
               "features": features,
               "ui": {"enabled": ui_enabled, "port": ui_port,
                      "url": f"http://{LOOPBACK}:{ui_port}" if ui_port else None,
                      "nodeFound": bool(node), "fallback": ui_enabled,
                      "reason": ui_note or (None if not ui_enabled or node else
                      "未找到 Node 18+；start 只会启动后端，安装 Node 后可启用后备界面")},
               "real": real_payload,
               "next": "start"}
    human = [
        f"已创建隔离预览：{home}",
        f"账号：{args.name}（{actor}）",
        "本地令牌只保存在 account.json（0600），不会打印。",
    ]
    if real:
        human += [
            f"真实模式：项目 {real['projectName']}，伙伴 {real['partnerName']}",
            f"模型：{REAL_MODEL}；原生 Claude Code：{real['claude']}",
            "模型网关与令牌只写入 0600 的模型设置文件；不进入输出、浏览器或日志。",
        ]
    if args.email:
        human.append("注意：预览不读取 SMTP 配置；邮箱账号只登记身份，不能用验证码登录或发信。")
    if ui_enabled and not node:
        human.append("注意：未找到 Node 18+；start 只启动后端。安装 Node 后可启用最小浏览器界面。")
    human.append("下一步：start")
    emit(payload, args.json, human)


def want_ui(args, config):
    if getattr(args, "ui", None) is True:
        return True
    if getattr(args, "no_ui", False):
        return False
    return bool(config.get("uiEnabled", False))


def ui_payload(ui):
    if not ui:
        return {"enabled": False, "running": False, "fallback": False}
    return {key: ui.get(key) for key in
            ("enabled", "running", "healthy", "url", "port", "pid",
             "fallback", "reason", "pairingCodeFile", "state", "error")
            if ui.get(key) is not None}


def real_payload(config, record, home):
    real = config.get("real")
    if not real:
        return {"enabled": False}
    runner = runner_status(record, home)
    return {"enabled": True, "projectId": real.get("projectId"),
            "projectName": real.get("projectName"),
            "partnerId": real.get("partnerId"),
            "partnerName": real.get("partnerName"),
            "model": real.get("model"), "mode": "real",
            "runner": runner}


def pairing_code(home):
    try:
        return ui_code_path(home).read_text(encoding="utf-8").strip()
    except OSError:
        return None


def command_start(args):
    home = home_path(args.data_dir)
    config = load_config(home)
    record, state = record_state(home)
    if state == "unverified":
        raise PreviewError(
            f"运行记录里的进程 {record.get('pid')} 无法验证属于本预览；"
            "为安全起见不会停止或覆盖它。确认后手动检查/删除 run.json，或换一个 --data-dir。"
        )
    if state == "verified":
        base = record["baseUrl"]
        provider = health(base)
        ui = ui_status(record)
        if want_ui(args, config) and not ui.get("healthy"):
            if ui.get("state") == "unverified":
                raise PreviewError("运行记录里的界面进程无法验证；不会停止或覆盖它。")
            ui = start_ui(home, config, base, record, args)
            record["ui"] = ui
            write_json(run_path(home), record)
        real = config.get("real")
        runner = runner_status(record, home)
        if real and not runner.get("running"):
            if runner.get("state") == "unverified":
                raise PreviewError("运行记录里的真实 runner 无法验证；不会停止或覆盖它。")
            python = backend_python(args.python or config.get("python"))
            runner = start_runner(home, python, real)
            record["runner"] = runner
            write_json(run_path(home), record)
        payload = {"ok": True, "alreadyRunning": True, "pid": record["pid"],
                   "port": record["port"], "baseUrl": base, "provider": provider,
                   "account": account_summary(home, config),
                   "ui": ui_payload({**ui, "url": ui.get("url") or
                                     (ui.get("baseUrl") if ui.get("enabled") else None)}),
                   "real": real_payload(config, record, home)}
        human = [f"预览已在运行（pid {record['pid']}）：{base}"]
        if ui.get("healthy"):
            human += [f"浏览器界面（最小后备）：{ui.get('baseUrl')}",
                      "配对码见本预览目录的 ui-code 文件；重新 start 会生成新码。"]
        if runner.get("running"):
            human.append(f"真实 runner 运行中（pid {runner.get('pid')}，模型 {REAL_MODEL}）。")
        emit(payload, args.json, human)
        return 0
    if state == "dead":
        ui = record.get("ui") or None
        ui_state = ui_process_state(ui.get("pid"), ui.get("port")) if ui else None
        runner = record.get("runner") or None
        runner_state = runner_process_state(runner.get("pid"), home) if runner else None
        if ui_state in ("verified", "unverified") or runner_state in ("verified", "unverified"):
            raise PreviewError("后端进程已结束，但界面或真实 runner 记录仍存在；先运行 stop 清理，或人工核对。")
        run_path(home).unlink(missing_ok=True)

    port = args.port or config["port"]
    if not 1 <= port <= 65535:
        raise PreviewError("--port 必须是 1 到 65535")
    if not port_free(port):
        raise PreviewError(f"端口 {port} 已被占用；停止占用它的进程或用 --port 选择另一个端口")
    python = backend_python(args.python or config.get("python"))
    ensure_private(home / "logs")
    log = log_path(home)
    with log.open("a", encoding="utf-8") as stream:
        os.chmod(log, 0o600)
        stream.write(f"\n=== preview start {now()} port={port} ===\n")
        stream.flush()
        child = subprocess.Popen(
            server_command(python, home, port), cwd=str(SERVER.parent),
            env=backend_env(config), stdin=subprocess.DEVNULL,
            stdout=stream, stderr=subprocess.STDOUT,
            start_new_session=(os.name != "nt"), close_fds=True,
        )
    record = {"schemaVersion": SCHEMA, "pid": child.pid, "port": port,
              "baseUrl": f"http://{LOOPBACK}:{port}", "startedAt": now(),
              "log": str(log), "server": str(SERVER), "database": str(database_path(home))}
    write_json(run_path(home), record)
    base = record["baseUrl"]
    ui = None
    runner = None
    try:
        provider = health(base, limit=args.timeout)
        me = None
        account = read_json(account_path(home)) or {}
        if account.get("token"):
            me = authenticated_me(base, account["token"])
            if me.get("actor", {}).get("id") != account.get("actorId"):
                raise PreviewError("服务返回的账号与本地记录不一致")
        if want_ui(args, config):
            ui = start_ui(home, config, base, record, args)
            record["ui"] = ui
            write_json(run_path(home), record)
        real = config.get("real")
        if real:
            runner = start_runner(home, python, real)
            record["runner"] = runner
            write_json(run_path(home), record)
    except BaseException:
        exit_code = child.poll()
        if runner and runner.get("pid") and is_alive(runner["pid"]):
            stop_process(runner["pid"], 5)
        if ui and ui.get("running") and is_alive(ui.get("pid")):
            stop_process(ui["pid"], 5)
        ui_code_path(home).unlink(missing_ok=True)
        if is_alive(child.pid):
            stop_process(child.pid, 5)
            exit_code = child.poll()
        run_path(home).unlink(missing_ok=True)
        log_tail = tail(log, 20)
        ui_tail = tail(ui_log_path(home), 10) if ui else []
        runner_tail = tail(runner_log_path(home), 20) if runner else []
        detail = "" if exit_code is None else f"（退出码 {exit_code}）"
        raise PreviewError("服务启动失败" + detail + "。日志末尾：\n"
                           + "\n".join(log_tail
                                       + (["--- ui ---"] + ui_tail if ui_tail else [])
                                       + (["--- runner ---"] + runner_tail if runner_tail else [])))
    payload = {"ok": True, "alreadyRunning": False, "pid": child.pid, "port": port,
               "baseUrl": base, "provider": provider, "log": str(log),
               "authenticated": bool(me), "actorId": (me or {}).get("actor", {}).get("id"),
               "account": account_summary(home, config),
               "ui": ui_payload({**ui, "url": (ui or {}).get("baseUrl")} if ui else None),
               "real": real_payload(config, record, home),
               "webUi": web_ui_state()}
    human = [
        f"预览已启动：{base}（pid {child.pid}）",
        f"日志：{log}",
        "健康：/api/auth/providers 和 /v1/me 均已应答。",
    ]
    if ui and ui.get("healthy"):
        human += [
            f"浏览器界面（最小后备，非原版 renderer）：{ui['baseUrl']}",
            f"配对码：{pairing_code(home)}",
            "配对码只由本机 start 输出并保存在 0600 的 ui-code 文件；重新 start 会更换。",
        ]
    elif ui:
        human.append("浏览器界面未启动：" + str(ui.get("reason", "未知原因")))
    if runner:
        human.append(f"真实 runner 已启动（pid {runner['pid']}，模型 {REAL_MODEL}）。")
    human.append("下一步：status / smoke / logs / stop")
    emit(payload, args.json, human)
    return 0


def stop_process(pid, timeout):
    def signal_process(number):
        try:
            # start() creates a session; only use the group kill when this pid leads it,
            # so a stale record can never signal an unrelated process group.
            if os.getpgid(pid) == pid:
                os.killpg(pid, number)
            else:
                os.kill(pid, number)
        except (ProcessLookupError, PermissionError):
            try:
                os.kill(pid, number)
            except ProcessLookupError:
                return False
        return True

    if not signal_process(signal.SIGTERM):
        return True
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not is_alive(pid):
            return True
        time.sleep(0.1)
    signal_process(signal.SIGKILL)
    for _ in range(50):
        if not is_alive(pid):
            return True
        time.sleep(0.1)
    return not is_alive(pid)


def command_stop(args):
    home = home_path(args.data_dir)
    load_config(home)
    record, state = record_state(home)
    if record is None:
        emit({"ok": True, "stopped": False, "alreadyStopped": True,
              "portListening": False}, args.json, ["预览没有在运行。"])
        return 0
    if state == "unverified":
        raise PreviewError(
            f"运行记录里的进程 {record.get('pid')} 无法验证属于本预览；"
            "为安全起见没有发送任何信号。确认后手动检查/删除 run.json。"
        )
    ui = record.get("ui") or None
    ui_state = ui_process_state(ui.get("pid"), ui.get("port")) if ui else None
    runner = record.get("runner") or None
    runner_state = runner_process_state(runner.get("pid"), home) if runner else None
    if ui_state == "unverified":
        raise PreviewError(
            f"界面进程 {ui.get('pid')} 无法验证属于本预览；"
            "为安全起见没有停止后端或界面。确认后手动检查/删除 run.json。"
        )
    if runner_state == "unverified":
        raise PreviewError(
            f"真实 runner 进程 {runner.get('pid')} 无法验证属于本预览；"
            "为安全起见没有停止任何进程。确认后手动检查/删除 run.json。"
        )
    runner_stopped = False
    if runner_state == "verified":
        runner_stopped = stop_process(runner["pid"], args.timeout)
        if not runner_stopped:
            raise PreviewError(f"真实 runner 进程 {runner['pid']} 未能在 {args.timeout:g} 秒内停止")
    ui_stopped = False
    if ui_state == "verified":
        ui_stopped = stop_process(ui["pid"], args.timeout)
        if not ui_stopped:
            raise PreviewError(f"界面进程 {ui['pid']} 未能在 {args.timeout:g} 秒内停止")
    if state == "verified":
        stopped = stop_process(record["pid"], args.timeout)
        if not stopped:
            raise PreviewError(f"进程 {record['pid']} 未能在 {args.timeout:g} 秒内停止")
    run_path(home).unlink(missing_ok=True)
    ui_code_path(home).unlink(missing_ok=True)
    payload = {"ok": True, "stopped": state == "verified", "alreadyStopped": state != "verified",
               "pid": record.get("pid"), "port": record.get("port"),
               "uiStopped": ui_stopped, "runnerStopped": runner_stopped,
               "portListening": port_listening(int(record.get("port", 0)))}
    human = [f"已停止预览进程 {record.get('pid')}。" if state == "verified"
             else "预览进程已不在运行。"]
    if runner_stopped:
        human.append("真实 runner 已停止。")
    if ui_stopped:
        human.append("界面进程也已停止。")
    emit(payload, args.json, human)
    return 0


def command_status(args):
    home = home_path(args.data_dir)
    config = load_config(home)
    record, state = record_state(home)
    account = account_summary(home, config)
    result = {"ok": False, "profile": str(home), "database": str(database_path(home)),
              "account": account, "webUi": web_ui_state(),
              "features": config.get("features", {}),
              "real": real_payload(config, record or {}, home)}
    if record is None:
        result.update(process=False, healthy=False)
        emit(result, args.json, [f"预览未运行：{home}"])
        return 3
    if state == "unverified":
        result.update(process=False, healthy=False, pid=record.get("pid"),
                      runRecordUnverified=True,
                      error="运行记录里的进程无法验证属于本预览；不会停止它，也不会删除记录。")
        emit(result, args.json, [f"预览运行记录无法验证：pid {record.get('pid')}"])
        return 3
    ui = ui_status(record)
    runner = runner_status(record, home)
    if state == "dead":
        result.update(process=False, healthy=False, pid=record.get("pid"), ui=ui, real=real_payload(config, record, home))
        if ui.get("state") == "unverified" or runner.get("state") == "unverified":
            result["error"] = "后端已结束，但界面或真实 runner 进程无法验证；记录保留。"
        elif ui.get("state") == "verified" or runner.get("state") == "verified":
            result["error"] = "后端已结束，但界面或真实 runner 仍在运行；请运行 stop。"
        else:
            run_path(home).unlink(missing_ok=True)
            if ui.get("state") in (None, "dead"):
                ui_code_path(home).unlink(missing_ok=True)
        emit(result, args.json, ["预览未运行。"])
        return 3
    base = record["baseUrl"]
    result.update(process=True, pid=record["pid"], port=record["port"], baseUrl=base,
                  startedAt=record.get("startedAt"), ui=ui,
                  real=real_payload(config, record, home))
    try:
        provider = health(base, limit=2)
        result.update(healthy=True, provider=provider)
        token = (read_json(account_path(home)) or {}).get("token")
        if token:
            me = authenticated_me(base, token)
            result.update(authenticated=True,
                          meActorId=me.get("actor", {}).get("id"),
                          capabilities=me.get("capabilities", {}))
        else:
            result["authenticated"] = False
    except PreviewError as error:
        result.update(healthy=False, error=str(error))
    real_enabled = bool(config.get("real"))
    result["ok"] = bool(result.get("healthy")) and (
        not ui.get("enabled") or ui.get("healthy") is True) and (
        not real_enabled or runner.get("running") is True)
    human = [f"预览 {'健康' if result['ok'] else '异常'}：{base}",
             f"进程：pid {record['pid']}；账号：{account.get('name')}（{account.get('actorId')}）",
             f"数据库：{database_path(home)}"]
    if ui.get("enabled"):
        human.append(f"浏览器界面（最小后备）：{ui.get('url')}（"
                     + ("健康" if ui.get("healthy") else "异常") + "）")
    else:
        human.append("浏览器界面未启用：" + str(ui.get("reason") or "init/start 时关闭"))
    if real_enabled:
        human.append(f"真实模式：项目 {config['real'].get('projectName')}，伙伴 "
                     f"{config['real'].get('partnerName')}，模型 {REAL_MODEL}；"
                     f"runner {'运行中' if runner.get('running') else '未运行'}")
    if result.get("error"):
        human.append("错误：" + result["error"])
    emit(result, args.json, human)
    return 0 if result["ok"] else 3


def command_restart(args):
    home = home_path(args.data_dir)
    load_config(home)
    record, state = record_state(home)
    if state == "unverified":
        raise PreviewError("运行记录里的进程无法验证属于本预览；不会停止它。")
    if record:
        runner = record.get("runner") or None
        runner_state = runner_process_state(runner.get("pid"), home) if runner else None
        ui = record.get("ui") or None
        ui_state = ui_process_state(ui.get("pid"), ui.get("port")) if ui else None
        if ui_state == "unverified" or runner_state == "unverified":
            raise PreviewError("界面或真实 runner 进程无法验证属于本预览；不会停止任何进程。")
        if runner_state == "verified":
            stop_process(runner["pid"], args.timeout)
        if ui_state == "verified":
            stop_process(ui["pid"], args.timeout)
        if state == "verified":
            stop_process(record["pid"], args.timeout)
        run_path(home).unlink(missing_ok=True)
        ui_code_path(home).unlink(missing_ok=True)
    return command_start(args)


def command_logs(args):
    home = home_path(args.data_dir)
    load_config(home)
    record, _state = record_state(home)
    record = record or {}
    path = Path(record.get("log") or log_path(home))
    lines = tail(path, args.lines)
    ui_path = Path((record.get("ui") or {}).get("log") or ui_log_path(home))
    ui_lines = tail(ui_path, args.lines)
    runner_path = Path((record.get("runner") or {}).get("log") or runner_log_path(home))
    runner_lines = tail(runner_path, args.lines)
    emit({"ok": True, "path": str(path), "lines": lines,
          "uiPath": str(ui_path), "uiLines": ui_lines,
          "runnerPath": str(runner_path), "runnerLines": runner_lines}, args.json,
         (["== 后端日志 =="] + (lines if lines else [f"{path} 还没有内容"])
          + ["== 界面日志 =="] + (ui_lines if ui_lines else [f"{ui_path} 还没有内容"])
          + ["== 真实 runner 日志 =="] + (runner_lines if runner_lines else [f"{runner_path} 还没有内容"])))


def _api(base, method, path, *, token=None, actor=None, body=None):
    status, payload = http_json(base, path, method=method, body=body, token=token, actor=actor)
    if status >= 400:
        detail = payload.get("error", {}).get("code") if isinstance(payload, dict) else None
        raise PreviewError(f"{method} {path} 返回 HTTP {status}" + (f"（{detail}）" if detail else ""))
    return payload


def command_smoke(args):
    home = home_path(args.data_dir)
    config = load_config(home)
    account = load_account(home)
    token = account.get("token")
    if not token:
        raise PreviewError(
            "这个预览账号使用邮箱登录，没有本地 bootstrap 令牌；smoke 需要 init-user 账号。"
            " 请用另一个预览目录 init --name 创建本地账号。"
        )
    record = running(home)
    if not record:
        raise PreviewError("预览没有运行；先运行 start")
    base = record["baseUrl"]
    health(base, limit=3)
    me = authenticated_me(base, token)
    if me.get("actor", {}).get("id") != account.get("actorId"):
        raise PreviewError("服务返回的账号与本地记录不一致")

    if args.check:
        evidence = read_json(smoke_path(home))
        if not evidence:
            raise PreviewError("还没有 smoke 记录；先运行 smoke")
        room = evidence["roomId"]
        snapshot = _api(base, "GET", f"/v1/conversations/{room}/snapshot", token=token)
        messages = {message["id"] for message in snapshot.get("messages", [])}
        missing = [item for item in (evidence["sourceMessageId"], evidence["answerMessageId"])
                   if item not in messages]
        result = {"ok": not missing, "checked": True, "roomId": room,
                  "sourceMessageId": evidence["sourceMessageId"],
                  "answerMessageId": evidence["answerMessageId"],
                  "messagesPresent": not missing,
                  "actorId": evidence.get("actorId")}
        emit(result, args.json, [("持久化检查通过：" if not missing else "持久化检查失败：")
                                 + evidence["roomId"]])
        return 0 if not missing else 3

    suffix = datetime.now().strftime("%Y-%m-%d %H:%M")
    # A fresh external id keeps this run's queue separate from an earlier interrupted smoke.
    bot = _api(base, "POST", "/v1/actors", token=token,
               body={"kind": "bot", "name": "Preview Runner",
                     "externalId": "preview-runner-" + uuid.uuid4().hex[:12],
                     "operationId": str(uuid.uuid4())})
    bot_id = bot.get("id")
    if not bot_id:
        raise PreviewError("登记预览伙伴失败")
    room = _api(base, "POST", "/v1/conversations", token=token,
                body={"kind": "group", "name": f"Preview smoke {suffix}",
                      "participants": [bot_id], "operationId": str(uuid.uuid4())})["id"]
    message = _api(base, "POST", f"/v1/conversations/{room}/messages", token=token,
                   body={"operationId": str(uuid.uuid4()),
                         "content": [{"type": "text",
                                      "text": "Preview smoke: please answer this task."}],
                         "mentions": [bot_id]})
    source_id = message["id"]
    execution = None
    for _ in range(10):
        claimed = _api(base, "POST", "/v1/executions/claim", token=token, actor=bot_id,
                       body={"operationId": str(uuid.uuid4()), "executorId": "preview-runner"})
        execution = claimed.get("execution")
        if execution:
            break
        time.sleep(0.2)
    if not execution:
        raise PreviewError("消息已写入，但任务队列没有交回执行")
    if execution.get("source_message_id") != source_id:
        raise PreviewError("任务队列交回了另一条消息的执行；请换一个预览目录重试")
    answer_text = "Preview Runner finished the synthetic task."
    execution_id = execution["id"]
    _api(base, "POST", f"/v1/conversations/{room}/executions/{execution_id}", token=token,
         actor=bot_id, body={"operationId": str(uuid.uuid4()), "action": "complete",
                             "executorId": "preview-runner", "epoch": execution["epoch"],
                             "content": [{"type": "text", "text": answer_text}]})
    messages = _api(base, "GET",
                    f"/v1/conversations/{room}/messages?all=true&limit=100", token=token)
    source = next((item for item in messages if item.get("id") == source_id), None)
    answer = next((item for item in messages
                   if item.get("authorId") == bot_id
                   and any(block.get("text") == answer_text for block in item.get("content", []))),
                  None)
    checks = {"me": True, "botRegistered": True, "groupCreated": True,
              "messagePosted": source is not None, "taskClaimed": True,
              "taskCompleted": answer is not None, "answerVisible": answer is not None}
    evidence = {"schemaVersion": SCHEMA, "ranAt": now(), "baseUrl": base,
                "actorId": account.get("actorId"), "botActorId": bot_id, "roomId": room,
                "sourceMessageId": source_id,
                "answerMessageId": answer["id"] if answer else None,
                "executionId": execution_id, "checks": checks}
    write_json(smoke_path(home), evidence)
    if not all(checks.values()):
        result = {"ok": False, **evidence}
        emit(result, args.json, ["smoke 未全部通过。", json.dumps(checks, ensure_ascii=False)])
        return 3
    emit({"ok": True, **evidence}, args.json, [
        "smoke 通过：账号、伙伴、群、消息、任务领取与完成均已验证。",
        f"群：{room}", f"任务：{execution_id}"])
    return 0


def parser():
    root = argparse.ArgumentParser(
        prog="preview-release.py",
        description="隔离的本机 Cindy 自建后端预览（仅回环地址）",
    )
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--data-dir", help="预览目录；也可用 CINDY_PREVIEW_HOME")
    common.add_argument("--python", help="装有 aiohttp 和 PyJWT 的 Python；也可用 CINDY_PREVIEW_PYTHON")
    common.add_argument("--json", action="store_true", help="只输出 JSON")
    commands = root.add_subparsers(dest="command", required=True)

    init = commands.add_parser("init", parents=[common],
                               help="创建预览目录和一个明确的本地账号")
    init.add_argument("--name", required=True, help="这个账号的显示名")
    init.add_argument("--email", help="登记邮箱身份；预览不读取 SMTP，不能用验证码发信/登录")
    init.add_argument("--port", type=int, default=DEFAULT_PORT)
    init.add_argument("--ui-port", type=int, help="最小浏览器界面的回环端口")
    init.add_argument("--no-ui", action="store_true", help="不准备最小浏览器界面")
    init.add_argument("--node", help="Node 18+ 可执行文件；也可用 CINDY_PREVIEW_NODE")
    init.add_argument("--region", choices=("global", "cn"), default="global")
    init.add_argument("--single-speaker", action="store_true")
    init.add_argument("--group-assistant", action="store_true")
    init.add_argument("--group-assistant-device", action="store_true")
    init.add_argument("--real", action="store_true",
                      help="启用真实模式：预配置项目/伙伴并运行本地原生模型 runner")
    init.add_argument("--partner-name", default="Implementation engineer")
    init.add_argument("--project-name", default="Preview project")
    init.add_argument("--claude", help=f"原生 Claude Code 路径；也可用 {CLAUDE_ENV}")
    init.set_defaults(handler=command_init)

    start = commands.add_parser("start", parents=[common],
                                help="启动后端（默认同时启动最小浏览器界面）并等待健康")
    start.add_argument("--port", type=int)
    start.add_argument("--timeout", type=float, default=25.0)
    start_ui = start.add_mutually_exclusive_group()
    start_ui.add_argument("--ui", dest="ui", action="store_true", default=None,
                          help="强制启动最小浏览器界面")
    start_ui.add_argument("--no-ui", dest="no_ui", action="store_true",
                          help="只启动后端，不启动浏览器界面")
    start.add_argument("--ui-port", type=int)
    start.add_argument("--node", help="Node 18+ 可执行文件")
    start.set_defaults(handler=command_start)

    status = commands.add_parser("status", parents=[common], help="查看进程和 HTTP 健康")
    status.set_defaults(handler=command_status)

    health = commands.add_parser("health", parents=[common], help="只查看 HTTP 健康（status 的别名）")
    health.set_defaults(handler=command_status)

    stop = commands.add_parser("stop", parents=[common], help="停止这个预览目录的进程")
    stop.add_argument("--timeout", type=float, default=10.0)
    stop.set_defaults(handler=command_stop)

    restart = commands.add_parser("restart", parents=[common], help="停止后重新启动")
    restart.add_argument("--port", type=int)
    restart.add_argument("--timeout", type=float, default=25.0)
    restart_ui = restart.add_mutually_exclusive_group()
    restart_ui.add_argument("--ui", dest="ui", action="store_true", default=None)
    restart_ui.add_argument("--no-ui", dest="no_ui", action="store_true")
    restart.add_argument("--ui-port", type=int)
    restart.add_argument("--node", help="Node 18+ 可执行文件")
    restart.set_defaults(handler=command_restart)

    logs = commands.add_parser("logs", parents=[common], help="查看预览日志")
    logs.add_argument("--lines", type=int, default=40)
    logs.set_defaults(handler=command_logs)

    smoke = commands.add_parser("smoke", parents=[common],
                                help="建群、发消息、领取并完成一次任务")
    smoke.add_argument("--check", action="store_true",
                       help="不改数据，只复查上次 smoke 的记录是否能读到")
    smoke.set_defaults(handler=command_smoke)
    return root


def main(argv=None):
    os.umask(0o077)
    args = parser().parse_args(argv)
    try:
        return args.handler(args)
    except PreviewError as error:
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False,
                             indent=2, sort_keys=True))
        else:
            print("错误：" + str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
