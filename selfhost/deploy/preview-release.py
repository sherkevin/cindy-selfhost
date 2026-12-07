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
    backup   create a verifiable archive of a stopped profile
    restore  restore an archive into a new private profile
    backup-verify  verify every file in a backup archive

Only the Python standard library is used here.  The backend itself is started
with a Python interpreter that can import aiohttp and PyJWT; see ``--python``.
"""
import argparse
import contextlib
import importlib.util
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

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None
try:
    import msvcrt
except ImportError:  # pragma: no cover - POSIX
    msvcrt = None

ROOT = Path(__file__).resolve().parents[2]
SERVER = ROOT / "selfhost" / "chat" / "server.py"
UI_SERVER = ROOT / "selfhost" / "deploy" / "preview-ui-server.mjs"
UI_PAGE = ROOT / "selfhost" / "deploy" / "preview-ui.html"
WEB_ADAPTER = ROOT / "apps" / "host" / "src" / "selfhost-web-groups.mjs"
PREVIEW_AGENT = ROOT / "selfhost" / "runner" / "preview_agent.py"
PREVIEW_PROVISION = ROOT / "selfhost" / "deploy" / "preview_provision.py"
PREVIEW_ADD_PARTNER = ROOT / "selfhost" / "deploy" / "preview_add_partner.py"
PREVIEW_HOT_ADD = ROOT / "selfhost" / "deploy" / "preview_hot_add.py"
PREVIEW_BACKUP = ROOT / "selfhost" / "deploy" / "preview_backup.py"
HOT_ADD_SOCKET = "runner/hot-add.sock"
RESTORE_MARKER = ".restore-in-progress.json"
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


def partner_root(home):
    return runner_dir(home) / "partners"


def partner_dir(home, index):
    return partner_root(home) / f"partner-{index}"


def partner_config_path(home, index):
    return partner_dir(home, index) / "runner.json"


def runner_settings_path(home):
    return runner_dir(home) / "model-settings.json"


def runner_manager_token_path(home):
    return partner_root(home) / "manager.token"


def partner_token_path(home, index):
    return partner_root(home) / f"partner-{index}.token"


def partner_state_path(home, index):
    return partner_dir(home, index) / "state"


def runner_provision_path(home):
    return runner_dir(home) / "provision.json"


def runner_ui_state_path(home):
    return runner_dir(home) / "ui-real.json"


def partner_log_path(home, index):
    return home / "logs" / f"runner-{index}.log"


def partner_receipt_path(home, index):
    return home / "logs" / f"runner-{index}-receipt.jsonl"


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
    # Administrative subprocesses need no media credential.  Keep the media
    # interface environment on the runner path only.
    env = {key: os.environ[key] for key in ("PATH", "HOME", "LANG", "LC_ALL", "TZ", "TMPDIR",
                                            "SYSTEMROOT", "COMSPEC")
           if key in os.environ}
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


MODEL_ENV_MODE = "inherit"
MODEL_ENV_BASE = "ANTHROPIC_BASE_URL"
MODEL_ENV_TOKENS = ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY")
MEDIA_ENV_NAMES = (
    "OPEN_CINDY_MEDIA_UNDERSTANDING_BASE_URL",
    "OPEN_CINDY_MEDIA_UNDERSTANDING_MODEL",
    "OPEN_CINDY_MEDIA_UNDERSTANDING_TOKEN",
    "OPEN_CINDY_MEDIA_UNDERSTANDING_API_KEY",
)


def model_env_presence():
    """Report which credential references are present, never their values."""
    base = os.environ.get(MODEL_ENV_BASE, "").strip()
    token_source = next(
        (key for key in MODEL_ENV_TOKENS if os.environ.get(key, "").strip()), None
    )
    return {"mode": MODEL_ENV_MODE, "baseUrlPresent": bool(base),
            "tokenSource": token_source}


def validate_model_env():
    """Fail closed at start/restart when the inherited environment is incomplete."""
    status = model_env_presence()
    if not status["baseUrlPresent"] or not status["tokenSource"]:
        raise PreviewError(
            "真实 runner 需要在 start/restart 时继承 ANTHROPIC_BASE_URL 和 "
            "ANTHROPIC_AUTH_TOKEN（或 ANTHROPIC_API_KEY）。预览不读取、不复制、"
            "也不写出任何凭据文件，缺少这些环境变量时拒绝启动。"
        )
    base = os.environ[MODEL_ENV_BASE].strip()
    parsed = urllib.parse.urlsplit(base)
    local = parsed.hostname in ("127.0.0.1", "localhost", "::1")
    if (parsed.scheme not in ("http", "https") or not parsed.hostname
            or parsed.username or parsed.password or parsed.query or parsed.fragment
            or (parsed.scheme == "http" and not local)):
        raise PreviewError("ANTHROPIC_BASE_URL 必须是 HTTPS，或回环 HTTP")
    return status


def inherited_model_env():
    """Return only the two approved references from the parent environment."""
    validate_model_env()
    key = next(key for key in MODEL_ENV_TOKENS if os.environ.get(key, "").strip())
    return {MODEL_ENV_BASE: os.environ[MODEL_ENV_BASE].strip(),
            key: os.environ[key].strip()}


def runner_env(model_values=None):
    # The media interface is explicitly runner-only.  Its four environment
    # names travel with the same inherited route as the text model reference;
    # neither value is written to profile/config/argv.
    env = {key: os.environ[key] for key in ("PATH", "HOME", "LANG", "LC_ALL", "TZ", "TMPDIR",
                                            "SYSTEMROOT", "COMSPEC", *MEDIA_ENV_NAMES)
           if key in os.environ}
    env.update(PYTHONUNBUFFERED="1", PYTHONDONTWRITEBYTECODE="1")
    # Reference-only model routing: the approved gateway is inherited at
    # start/restart. It is never written to a file, argv, log or API.
    if model_values:
        env.update(model_values)
    return env


def runner_process_state(pid, home, index):
    return process_state(pid, [
        str(PREVIEW_AGENT),
        ("--config", str(partner_config_path(home, index))),
        ("--state", str(partner_state_path(home, index))),
        ("--token-file", str(partner_token_path(home, index))),
        ("--receipt", str(partner_receipt_path(home, index))),
    ])


def partner_status(record, home, index, partner):
    records = record.get("runners") or [] if isinstance(record, dict) else []
    runner = next((item for item in records if item.get("index") == index), None)
    if not runner:
        return {"enabled": True, "running": False, "state": "missing",
                "index": index, "partnerId": partner.get("partnerId"),
                "partnerName": partner.get("partnerName"), "model": REAL_MODEL}
    state = runner_process_state(runner.get("pid"), home, index)
    return {"enabled": True, "running": state == "verified", "state": state,
            "index": index, "partnerId": partner.get("partnerId"),
            "partnerName": partner.get("partnerName"),
            "pid": runner.get("pid"), "log": runner.get("log"),
            "stateDir": runner.get("stateDir"), "model": runner.get("model"),
            "role": runner.get("role"), "harness": runner.get("harness"),
            "receipt": runner.get("receipt")}


def runners_status(record, home, real):
    if not real:
        return []
    return [partner_status(record, home, index, partner)
            for index, partner in enumerate(real.get("partners", []), 1)]


def check_runner(home, python, index, env=None):
    command = [python, str(PREVIEW_AGENT),
               "--config", str(partner_config_path(home, index)),
               "--token-file", str(partner_token_path(home, index)),
               "--state", str(partner_state_path(home, index)), "--check" if env is not None else "--check-config"]
    result = subprocess.run(command, cwd=str(ROOT), env=runner_env(env),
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


def sync_ui_state(home, real):
    """Regenerate the credential-free UI view from the authoritative config."""
    write_json(runner_ui_state_path(home), {
        "mode": "real",
        "projectId": real["projectId"],
        "projectName": real["projectName"],
        "publisherId": real.get("publisherId"),
        "model": real["model"],
        "modelEnv": real.get("modelEnv"),
        "managerTokenFile": real["managerTokenFile"],
        "partners": [{"id": partner["partnerId"], "name": partner["partnerName"]}
                     for partner in real.get("partners", [])],
    })


def hot_add_supported():
    return hasattr(socket, "AF_UNIX") and sys.platform.startswith("linux")


def hot_add_log_path(home):
    return home / "logs" / "hot-add.log"


def hot_add_process_state(pid, home):
    if not hot_add_supported():
        return "unverified"
    return process_state(pid, [
        str(PREVIEW_HOT_ADD),
        ("--home", str(home)),
        ("--socket", HOT_ADD_SOCKET),
    ])


def hot_add_status(record, home=None):
    entry = record.get("hotAdd") if isinstance(record, dict) else None
    if not entry or not entry.get("enabled"):
        return {"enabled": False,
                "reason": (entry or {}).get("reason") or
                ("unsupported platform" if not hot_add_supported()
                 else "not started")}
    if entry.get("socket") != HOT_ADD_SOCKET:
        return {"enabled": True, "running": False, "state": "unverified",
                "pid": entry.get("pid"), "socket": entry.get("socket"),
                "modelEnv": bool(entry.get("modelEnv")), "log": entry.get("log"),
                "error": "unexpected hot-add socket name"}
    state = hot_add_process_state(entry.get("pid"), home) if home else "unverified"
    return {"enabled": True, "running": state == "verified", "state": state,
            "pid": entry.get("pid"), "socket": entry.get("socket"),
            "modelEnv": bool(entry.get("modelEnv")), "log": entry.get("log")}


def start_hot_add(home, python, model_values):
    """Start the private filesystem-socket controller; never TCP."""
    if not hot_add_supported():
        return {"enabled": False, "reason": "平台不支持热添加（需要 Linux 私有 Unix 套接字）"}
    for path in (PREVIEW_HOT_ADD, PREVIEW_ADD_PARTNER):
        if not path.is_file():
            return {"enabled": False, "reason": f"缺少热添加文件：{path}"}
    ensure_private(home / "logs")
    log = hot_add_log_path(home)
    with log.open("a", encoding="utf-8") as stream:
        os.chmod(log, 0o600)
        stream.write(f"\n=== preview hot-add controller start {now()} socket={HOT_ADD_SOCKET} ===\n")
        stream.flush()
        child = subprocess.Popen(
            [python, str(PREVIEW_HOT_ADD), "--home", str(home),
             "--socket", HOT_ADD_SOCKET, "--python", python],
            cwd=str(home), env=runner_env(model_values), stdin=subprocess.DEVNULL,
            stdout=stream, stderr=subprocess.STDOUT,
            start_new_session=(os.name != "nt"), close_fds=True,
        )
    time.sleep(0.25)
    if child.poll() is not None:
        detail = "\n".join(tail(log, 10))
        return {"enabled": False, "reason": "热添加控制器启动失败",
                "log": str(log), "detail": detail}
    return {"enabled": True, "pid": child.pid, "socket": HOT_ADD_SOCKET,
            "modelEnv": bool(model_values), "log": str(log), "startedAt": now()}


def ensure_hot_add(record, home, python, model_values, with_env):
    entry = record.get("hotAdd")
    if entry and entry.get("enabled"):
        state = hot_add_process_state(entry.get("pid"), home)
        if state == "unverified":
            raise PreviewError("热添加控制器进程无法验证；不会覆盖它")
        if state == "verified" and (not with_env or entry.get("modelEnv")):
            return entry
        if state == "verified":
            stop_process(entry["pid"], 5)
    entry = start_hot_add(home, python, model_values)
    record["hotAdd"] = entry
    write_json(run_path(home), record)
    return entry


def stop_hot_add(record, home, timeout):
    entry = record.get("hotAdd") if isinstance(record, dict) else None
    if not entry or not entry.get("enabled"):
        return False, None
    state = hot_add_process_state(entry.get("pid"), home)
    if state == "unverified":
        return False, "unverified"
    if state == "verified" and not stop_process(entry["pid"], timeout):
        return False, "timeout"
    return state == "verified", None


def provision_real(home, python, owner, partner_names, project_name, claude, port, *, workspace_tools=False):
    ensure_private(runner_dir(home))
    ensure_private(partner_root(home))
    # Credential-free reference only. The runner receives the approved gateway
    # from the inherited process environment at start/restart.
    write_json(runner_settings_path(home), {
        "schemaVersion": 1,
        "model": REAL_MODEL,
        "model_env": MODEL_ENV_MODE,
        "env": {},
    })
    command = [python, str(PREVIEW_PROVISION),
               "--db", str(database_path(home)),
               "--owner", owner,
               "--project-name", project_name,
               "--tokens-dir", str(partner_root(home)),
               "--out", str(runner_provision_path(home))]
    for name in partner_names:
        command += ["--partner", name]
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
    partners = []
    checks = []
    for index, partner in enumerate(provisioned["partners"], 1):
        ensure_private(partner_dir(home, index))
        ensure_private(partner_state_path(home, index))
        config = {
            "base_url": f"http://{LOOPBACK}:{port}",
            "actor_id": partner["partnerId"],
            "role": partner["partnerName"],
            "harness": "claude",
            "binary": claude,
            "model": REAL_MODEL,
            "model_env": True,
            "instructions": REAL_INSTRUCTIONS,
            "members": {},
            "project_files": False,
            "workspace_tools": bool(workspace_tools),
        }
        write_json(partner_config_path(home, index), config)
        checks.append(check_runner(home, python, index))
        partners.append({
            "index": index,
            "partnerId": partner["partnerId"],
            "partnerName": partner["partnerName"],
            "runnerConfig": str(partner_config_path(home, index)),
            "tokenFile": partner["runnerTokenFile"],
            "stateDir": str(partner_state_path(home, index)),
            "log": str(partner_log_path(home, index)),
            "receipt": str(partner_receipt_path(home, index)),
        })
    real = {
        "enabled": True,
        "projectId": provisioned["projectId"],
        "projectName": provisioned["projectName"],
        "publisherId": provisioned.get("publisherId"),
        "model": REAL_MODEL,
        "modelEnv": MODEL_ENV_MODE,
        "claude": claude,
        "managerTokenFile": str(runner_manager_token_path(home)),
        "settingsFile": str(runner_settings_path(home)),
        "partners": partners,
        "checks": checks,
    }
    # The Node shell reads only this credential-free reference; the manager token
    # stays in its own 0600 file.
    sync_ui_state(home, real)
    return real


def start_runner(home, python, real, partner, model_values):
    index = partner["index"]
    for path in (PREVIEW_AGENT, partner_config_path(home, index),
                 partner_token_path(home, index), runner_settings_path(home),
                 Path(real["claude"])):
        if not path.is_file():
            raise PreviewError(f"真实 runner 缺少文件：{path}")
    ensure_private(partner_state_path(home, index))
    check_runner(home, python, index, model_values)
    log = partner_log_path(home, index)
    with log.open("a", encoding="utf-8") as stream:
        os.chmod(log, 0o600)
        stream.write(f"\n=== preview runner {index} start {now()} "
                     f"role={partner['partnerName']} model={REAL_MODEL} ===\n")
        stream.flush()
        child = subprocess.Popen(
            [python, str(PREVIEW_AGENT),
             "--config", str(partner_config_path(home, index)),
             "--token-file", str(partner_token_path(home, index)),
             "--state", str(partner_state_path(home, index)),
             "--receipt", str(partner_receipt_path(home, index))],
            cwd=str(ROOT), env=runner_env(model_values), stdin=subprocess.DEVNULL,
            stdout=stream, stderr=subprocess.STDOUT,
            start_new_session=(os.name != "nt"), close_fds=True,
        )
    time.sleep(0.3)
    if child.poll() is not None:
        raise PreviewError(f"真实 runner {index} 启动后立即退出。日志末尾：\n" +
                           "\n".join(tail(log, 20)))
    return {"index": index, "partnerId": partner["partnerId"],
            "partnerName": partner["partnerName"], "pid": child.pid,
            "log": str(log), "stateDir": str(partner_state_path(home, index)),
            "config": str(partner_config_path(home, index)),
            "tokenFile": str(partner_token_path(home, index)),
            "receipt": str(partner_receipt_path(home, index)), "model": REAL_MODEL,
            "role": partner["partnerName"], "harness": "claude",
            "startedAt": now()}


def start_runners(home, python, real, model_values):
    started = []
    try:
        for partner in real["partners"]:
            started.append(start_runner(home, python, real, partner, model_values))
        return started
    except BaseException:
        for runner in started:
            if is_alive(runner["pid"]):
                stop_process(runner["pid"], 5)
        raise


def lock_supported():
    return fcntl is not None or msvcrt is not None


def _acquire(descriptor):
    if fcntl is not None:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    else:
        os.lseek(descriptor, 0, os.SEEK_SET)
        msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)


def _release(descriptor):
    if fcntl is not None:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
    else:
        os.lseek(descriptor, 0, os.SEEK_SET)
        msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)


@contextlib.contextmanager
def lifecycle_lock(home, timeout=120.0):
    """Serialize add/start/stop/restart so run.json cannot be lost or resurrected.

    Uses flock on POSIX and msvcrt byte locking on Windows. If neither is
    available the operation fails closed instead of running unserialized.
    """
    if not lock_supported():
        raise PreviewError("当前平台没有受支持的文件锁；拒绝执行并发敏感的预览操作")
    ensure_private(home)
    descriptor = os.open(home / "lifecycle.lock", os.O_RDWR | os.O_CREAT, 0o600)
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                _acquire(descriptor)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise PreviewError("另一个预览生命周期操作正在进行；请稍后重试")
                time.sleep(0.05)
        yield
    finally:
        try:
            _release(descriptor)
        finally:
            os.close(descriptor)


@contextlib.contextmanager
def original_web_lock(home, timeout=120.0):
    """Compatible with original-web.py's original-web/lifecycle.lock.

    Preview start/stop/add/backup take this after the root lifecycle and add
    locks. The published original-web launcher takes the same file around its
    own start/stop, so neither entry can inspect or mutate a half-started peer.
    """
    if not lock_supported():
        raise PreviewError("当前平台没有受支持的文件锁；拒绝执行并发敏感的预览操作")
    ensure_private(home)
    (home / "original-web").mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(home / "original-web" / "lifecycle.lock",
                         os.O_RDWR | os.O_CREAT, 0o600)
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                _acquire(descriptor)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise PreviewError("原版网页入口正在启动/停止；请稍后重试")
                time.sleep(0.05)
        yield
    finally:
        try:
            _release(descriptor)
        finally:
            os.close(descriptor)


def _original_web_start_time(pid):
    try:
        fields = (Path("/proc") / str(int(pid)) / "stat").read_text().rsplit(") ", 1)[1].split()
        return None if fields[0] in ("Z", "X") else fields[19]
    except (OSError, TypeError, ValueError, IndexError):
        return None


def original_web_live(home):
    """Return live original-web process records, respecting its start times."""
    path = Path(home) / "original-web" / "state.json"
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        # An unreadable state record cannot prove the entry is stopped.
        return [{"pid": "unknown", "corruptState": True}]
    live = []
    for record in data.get("processes") or []:
        pid, start = record.get("pid"), record.get("startTime")
        if not is_alive(pid):
            continue
        actual = _original_web_start_time(pid)
        if actual is None or start is None or actual == str(start):
            live.append(record)
    return live


def require_original_web_stopped(home, action):
    live = original_web_live(home)
    if live:
        pids = ", ".join(str(record.get("pid")) for record in live)
        raise PreviewError(
            f"原版网页入口仍在运行或状态无法确认（pid {pids}）；{action}前请先执行 "
            f"python selfhost/deploy/original-web.py stop --profile {home}")


@contextlib.contextmanager
def add_lock(home, timeout=120.0):
    """Serialize provisioning writes without touching the lifecycle registry."""
    if not lock_supported():
        raise PreviewError("当前平台没有受支持的文件锁；拒绝执行伙伴添加")
    ensure_private(partner_root(home))
    descriptor = os.open(partner_root(home) / ".add.lock",
                         os.O_RDWR | os.O_CREAT, 0o600)
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                _acquire(descriptor)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise PreviewError("另一个伙伴添加操作正在进行；请稍后重试")
                time.sleep(0.05)
        yield
    finally:
        try:
            _release(descriptor)
        finally:
            os.close(descriptor)


def run_add_script(home, python, name=None, remove_partner_id=None):
    command = [python, str(PREVIEW_ADD_PARTNER), "--data-dir", str(home)]
    if remove_partner_id is not None:
        command += ["--remove", "--partner-id", remove_partner_id]
    else:
        command += ["--name", name]
    # One-shot partner provisioning does not start a runner or read model
    # credentials; it must not receive the media interface token either.
    result = subprocess.run(command, cwd=str(ROOT), env=admin_env(),
                            capture_output=True, text=True, timeout=120)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().splitlines()
        raise PreviewError("伙伴配置写入失败：" +
                           (" / ".join(detail[-3:]) if detail else
                            f"退出码 {result.returncode}"))
    try:
        return json.loads(result.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError) as error:
        raise PreviewError("伙伴配置写入没有返回 JSON") from error


def command_add_partner(args):
    home = home_path(args.data_dir)
    config = load_config(home)
    real = config.get("real")
    if not real or not real.get("enabled"):
        raise PreviewError("当前预览不是真实模式；不能添加真实伙伴")
    name = args.name.strip()
    if not name or len(name) > 100:
        raise PreviewError("伙伴名称必须非空且不超过 100 个字符")
    python = backend_python(args.python or config.get("python"))
    forced_cold = bool(getattr(args, "no_runner", False))
    if forced_cold:
        # Explicit cold add: no run.json, hot state, process probe or gateway.
        with add_lock(home), original_web_lock(home):
            require_original_web_stopped(home, "添加伙伴")
            return _add_partner_locked(home, args, python, forced_cold=True)
    with lifecycle_lock(home), add_lock(home), original_web_lock(home):
        require_original_web_stopped(home, "添加伙伴")
        return _add_partner_locked(home, args, python, forced_cold=False)


def _add_partner_locked(home, args, python, forced_cold):
    if (home / RESTORE_MARKER).exists():
        raise PreviewError("预览目录有一次未完成的恢复；先完成 restore，再添加伙伴")
    runner = None        # reused or newly started runner record for the response
    spawned = None       # only a process this invocation started, after ownership verification
    created = False
    partner_id = None
    committed = False
    record = None
    state = None
    if not forced_cold:
        record, state = record_state(home)
        if state == "unverified":
            raise PreviewError("运行记录里的进程无法验证；不会添加伙伴或改动 runner")
    try:
        added = run_add_script(home, python, name=args.name.strip())
        created = not added.get("existing", False)
        partner_id = added.get("partnerId")
        config = load_config(home)
        real = config["real"]
        partner = next(item for item in real["partners"]
                       if item.get("partnerId") == partner_id)
        sync_ui_state(home, real)
        runner_started = False
        live = (not forced_cold and bool(record) and state == "verified"
                and record.get("runnerMode") == "enabled")
        if live:
            model_values = inherited_model_env()  # fail closed before adding a live runner
            existing = next((item for item in record.get("runners", [])
                             if item.get("index") == partner["index"]), None)
            existing_state = (runner_process_state(existing.get("pid"), home,
                                                   partner["index"])
                              if existing else "missing")
            if existing_state == "unverified":
                raise PreviewError("已有 runner 记录无法验证；不会覆盖它")
            if existing_state == "verified":
                runner = existing
            else:
                runner = start_runner(home, python, real, partner, model_values)
                spawned = {"pid": runner["pid"], "index": partner["index"]}
            by_index = {item["index"]: item for item in record.get("runners", [])
                        if item.get("index") != partner["index"]}
            by_index[partner["index"]] = runner
            record["runners"] = [by_index[index] for index in sorted(by_index)]
            record["runnerMode"] = "enabled"
            write_json(run_path(home), record)
            committed = True
            runner_started = True
        else:
            # Cold add publishes the partner config only; run.json is untouched.
            committed = True
        payload = {
            "ok": True,
            "partner": {
                "index": partner["index"],
                "partnerId": partner["partnerId"],
                "partnerName": partner["partnerName"],
            },
            "runnerStarted": runner_started,
            "restartRequired": not runner_started,
            "existing": bool(added.get("existing")),
        }
        if runner:
            payload["runner"] = {"index": runner["index"], "pid": runner["pid"],
                                 "partnerName": runner["partnerName"]}
        emit(payload, args.json, [
            f"已添加真实伙伴：{partner['partnerName']}（index {partner['index']}）",
            ("新 runner 已启动（pid %s）。" % runner["pid"]) if runner_started
            else "新 runner 将在下次 restart 启动。",
        ])
        return 0
    except BaseException as error:
        reason = str(error) if isinstance(error, PreviewError) else (
            f"{type(error).__name__}: {error}")
        if committed:
            # The operation is already published in config/run.json. An output
            # failure must not roll back or stop its runner.
            raise PreviewError("添加伙伴已提交，但输出失败；重试同一名称可恢复（"
                               + reason[:200] + "）") from error
        stopped = False
        if spawned and is_alive(spawned["pid"]) and runner_process_state(
                spawned["pid"], home, spawned["index"]) == "verified":
            stopped = stop_process(spawned["pid"], 5)
        cleaned = False
        if created and partner_id:
            try:
                removed = run_add_script(home, python, remove_partner_id=partner_id)
                cleaned = (bool(removed.get("removed"))
                           and removed.get("actorCleanup") != "failed")
            except PreviewError:
                cleaned = False
        suffix = "；本次启动的新 runner 已停止" if stopped else ""
        if cleaned:
            suffix += "；新伙伴配置已回滚"
        elif created:
            suffix += "；回滚未完成，请运行 stop 后人工核对"
        raise PreviewError("添加伙伴失败" + suffix + "（" + reason[:200] + "）") from error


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


def _windows_process_alive(pid):
    """Non-mutating Windows liveness check via OpenProcess/GetExitCodeProcess."""
    try:
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return False


def is_alive(pid, platform=None):
    if not isinstance(pid, int) or pid <= 0:
        return False
    if (platform or os.name) == "nt":
        return _windows_process_alive(pid)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def process_cmdline(pid, platform=None):
    """Read the process command line without mutating the target process."""
    if (platform or os.name) == "nt":
        shell = shutil.which("powershell") or shutil.which("pwsh")
        if not shell:
            raise FileNotFoundError("PowerShell is unavailable")
        script = (f"(Get-CimInstance Win32_Process -Filter \"ProcessId={int(pid)}\")"
                  ".CommandLine")
        probe = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", script],
                               capture_output=True, text=True, timeout=8)
        if probe.returncode == 0 and probe.stdout.strip():
            return probe.stdout.encode("utf-8", "replace")
        raise FileNotFoundError("process command line unavailable")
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


def _cmdline_matches(argv, expected):
    """Match exact argv tokens and whole option/value pairs; reject ambiguity."""
    for item in expected:
        if isinstance(item, tuple):
            flag, value = item
            positions = [index for index, token in enumerate(argv) if token == flag]
            if len(positions) != 1:
                return False
            index = positions[0]
            if index + 1 >= len(argv) or argv[index + 1] != value:
                return False
        elif argv.count(item) != 1:
            return False
    return True


def process_state(pid, expected):
    """Classify a recorded pid without ever treating an unverifiable pid as ours.

    On Linux the NUL-separated /proc cmdline is matched token-by-token and
    option-by-value. Other platforms have no reliable argv proof, so a live
    process is always ``unverified`` (cold add does not probe processes).
    """
    if not is_alive(pid):
        return "dead"
    if not sys.platform.startswith("linux"):
        return "unverified"
    try:
        raw = process_cmdline(pid)
    except OSError:
        return "unverified"
    argv = [part.decode("utf-8", "replace") for part in raw.split(b"\0") if part]
    return "verified" if _cmdline_matches(argv, expected) else "unverified"


def database_process_state(pid, home):
    return process_state(pid, [str(SERVER), ("--db", str(database_path(home)))])


def process_matches(pid, home):
    """Only trust run.json when /proc proves this is the server for our database."""
    return database_process_state(pid, home) == "verified"


def ui_process_state(pid, ui_port):
    return process_state(pid, [str(UI_SERVER), ("--port", str(ui_port))])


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


def model_ui_config_path(home):
    return runner_dir(home) / "model-ui.json"


def _default_model_ui(home):
    settings = read_json(runner_settings_path(home)) or {}
    model = settings.get("model") if isinstance(settings, dict) else None
    if not isinstance(model, str) or not model.strip():
        return None
    model = model.strip()
    return {
        "schemaVersion": 1,
        "providerId": "approved-gateway",
        "providerName": "Approved loopback model",
        "model": model,
        "allowedModels": [model],
        "modelMatch": "exact",
        "providerModels": { "approved-gateway": [{
            "id": model, "name": model, "contextWindow": None, "maxOutput": None,
            "efforts": ["low", "high", "max"], "defaultEffort": "high",
        }] },
        "chain": [{"providerId": "approved-gateway", "model": model}],
        "requestedEffort": "high",
    }


def prepare_model_ui(home):
    """Project an operator model config into the private Web page contract.

    The existing ``runner/model-ui.json`` or the legal ``runner/model-settings.json``
    is the source.  This function never accepts a route or credential from the
    browser and never writes a credential value; the generated profile uses an
    environment reference only.
    """
    path = model_ui_config_path(home)
    document = read_json(path)
    if document is None:
        document = _default_model_ui(home)
    if document is None:
        return None, "未配置模型页：请先提供 runner/model-ui.json 或合法的 runner/model-settings.json。"
    if not isinstance(document, dict) or document.get("schemaVersion", 1) != 1:
        return None, "模型页配置格式无效：需要 schemaVersion 1 的 JSON 对象。"
    provider_id = document.get("providerId")
    provider_name = document.get("providerName", provider_id)
    model = document.get("model")
    if not isinstance(provider_id, str) or not provider_id or not isinstance(model, str) or not model:
        return None, "模型页配置缺少 providerId/model。"
    allowed = document.get("allowedModels") or [model]
    if not isinstance(allowed, list) or not allowed or model not in allowed:
        return None, "模型页 allowedModels 必须包含当前模型。"
    match = document.get("modelMatch", "exact")
    if match not in ("exact", "base") or (match == "exact" and allowed != [model]):
        return None, "模型页 modelMatch/allowedModels 组合无效。"
    chain = document.get("chain") or [{"providerId": provider_id, "model": model}]
    if not isinstance(chain, list) or not chain:
        return None, "模型页必须提供非空的显式辅助模型链。"
    base_url = os.environ.get(MODEL_ENV_BASE, "").strip()
    token_key = next((key for key in MODEL_ENV_TOKENS if os.environ.get(key, "").strip()), None)
    if not base_url or not token_key:
        return None, "模型页需要启动进程继承 ANTHROPIC_BASE_URL 和 ANTHROPIC_AUTH_TOKEN/API_KEY。"
    root = runner_dir(home) / "model-ui"
    ensure_private(root)
    profiles = root / "profiles"
    ensure_private(profiles)
    profile_path = profiles / "approved-gateway.json"
    write_json(profile_path, {
        "schemaVersion": 1, "id": "approved-gateway", "name": provider_name,
        "engine": "claude-code", "providerId": provider_id, "providerName": provider_name,
        "model": model, "modelMatch": match, "allowedModels": allowed,
        "env": {"ANTHROPIC_BASE_URL": base_url, token_key: "${" + token_key + "}"},
    })
    provider_models = document.get("providerModels")
    if not isinstance(provider_models, dict):
        provider_models = {provider_id: [{
            "id": model, "name": provider_name,
            "contextWindow": document.get("contextWindow"),
            "maxOutput": document.get("maxOutputTokens"),
            "efforts": document.get("efforts", ["low", "high", "max"]),
            "defaultEffort": document.get("defaultEffort", "high"),
        }]}
    providers_path = root / "providers.json"
    provider_models_path = root / "provider-models.json"
    chain_path = root / "chain.json"
    write_json(providers_path, {"version": 1, "providers": [], "presets": []})
    write_json(provider_models_path, {"schemaVersion": 1, "providers": provider_models})
    write_json(chain_path, {"models": chain})
    health = document.get("health")
    health_path = None
    if isinstance(health, dict):
        health_path = root / "health.json"
        write_json(health_path, {"schemaVersion": 1, "observations": health})
    prices = document.get("prices")
    prices_path = None
    if isinstance(prices, dict) and prices:
        prices_path = root / "prices.json"
        write_json(prices_path, {"schemaVersion": 1, "prices": prices})
    return {
        "modelPython": sys.executable,
        "modelCli": str(ROOT / "selfhost" / "models" / "model_cli.py"),
        "modelConfigDir": str(profiles),
        "modelProfile": "approved-gateway",
        "modelCatalog": str(providers_path),
        "modelProviderModels": str(provider_models_path),
        "modelChain": str(chain_path),
        "modelHealth": str(health_path) if health_path else None,
        "modelPrices": str(prices_path) if prices_path else None,
        "modelStateDir": str(root / "state"),
        "modelRequestedEffort": document.get("requestedEffort", "high"),
        "modelEnv": {MODEL_ENV_BASE: base_url, token_key: os.environ[token_key].strip()},
        "modelUi": True,
    }, None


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
    model_page = ROOT / "selfhost" / "deploy" / "model-health.html"
    model_page_module = ROOT / "selfhost" / "deploy" / "model-health-page.mjs"
    provider_page = ROOT / "selfhost" / "deploy" / "provider-settings.html"
    provider_page_module = ROOT / "selfhost" / "deploy" / "provider-settings-page.mjs"
    billing_page = ROOT / "selfhost" / "deploy" / "billing.html"
    billing_page_module = ROOT / "selfhost" / "deploy" / "billing-page.mjs"
    for path, label in ((UI_SERVER, "preview-ui-server.mjs"), (UI_PAGE, "preview-ui.html"),
                        (model_page, "model-health.html"), (model_page_module, "model-health-page.mjs"),
                        (provider_page, "provider-settings.html"), (provider_page_module, "provider-settings-page.mjs"),
                        (billing_page, "billing.html"), (billing_page_module, "billing-page.mjs"),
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
    model_ui, model_ui_reason = prepare_model_ui(home)
    command = [node, str(UI_SERVER), "--base", base, "--port", str(ui_port),
               "--account-file", str(account_path(home)),
               "--code-file", str(ui_code_path(home))]
    provider_dir = runner_dir(home) / "provider-profiles"
    provider_state = runner_dir(home) / "provider-state"
    ensure_private(provider_dir)
    ensure_private(provider_state)
    command += ["--provider-dir", str(provider_dir), "--provider-state-dir", str(provider_state),
                "--provider-python", sys.executable,
                "--provider-cli", str(ROOT / "selfhost" / "models" / "model_cli.py")]
    usage_dir = runner_dir(home) / "usage"
    ensure_private(usage_dir)
    command += ["--usage-dir", str(usage_dir), "--usage-python", sys.executable,
                "--usage-cli", str(ROOT / "selfhost" / "models" / "usage_ledger_cli.py")]
    billing_dir = runner_dir(home) / "billing"
    ensure_private(billing_dir)
    command += ["--billing-dir", str(billing_dir), "--billing-python", sys.executable,
                "--billing-cli", str(ROOT / "selfhost" / "models" / "billing_ledger_cli.py")]
    if model_ui:
        command += ["--model-python", model_ui["modelPython"],
                    "--model-cli", model_ui["modelCli"],
                    "--model-config-dir", model_ui["modelConfigDir"],
                    "--model-profile", model_ui["modelProfile"],
                    "--model-catalog", model_ui["modelCatalog"],
                    "--model-provider-models", model_ui["modelProviderModels"],
                    "--model-chain", model_ui["modelChain"],
                    "--model-state-dir", model_ui["modelStateDir"],
                    "--model-requested-effort", model_ui["modelRequestedEffort"]]
        if model_ui.get("modelHealth"):
            command += ["--model-health", model_ui["modelHealth"]]
        if model_ui.get("modelPrices"):
            command += ["--model-prices", model_ui["modelPrices"]]
    if config.get("real"):
        command += ["--real-file", str(runner_ui_state_path(home)),
                    "--data-dir", str(home),
                    "--hot-add-socket", HOT_ADD_SOCKET,
                    "--add-partner-script", str(Path(__file__).resolve()),
                    "--python", str(config.get("python") or sys.executable)]
    # The UI server is a loopback HTTP process. It never receives the model
    # gateway; hot add goes through the private Unix-socket controller.
    ui_env = node_env()
    if model_ui:
        # The loopback UI process performs the approved model one-shot on behalf
        # of the paired page; the browser never receives these values.
        ui_env.update(model_ui["modelEnv"])
    else:
        try:
            ui_env.update(inherited_model_env())
        except PreviewError:
            pass
    with log.open("a", encoding="utf-8") as stream:
        os.chmod(log, 0o600)
        stream.write(f"\n=== preview ui start {now()} port={ui_port} ===\n")
        stream.flush()
        child = subprocess.Popen(
            command, cwd=str(ROOT), env=ui_env, stdin=subprocess.DEVNULL,
            stdout=stream, stderr=subprocess.STDOUT,
            start_new_session=(os.name != "nt"), close_fds=True,
        )
    ui = {"enabled": True, "running": True, "pid": child.pid, "port": ui_port,
          "baseUrl": f"http://{LOOPBACK}:{ui_port}", "log": str(log),
          "pairingCodeFile": str(ui_code_path(home)), "startedAt": now(),
          "fallback": True, "adapter": str(WEB_ADAPTER),
          "modelUi": bool(model_ui), "modelUiReason": model_ui_reason}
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
        model_status = model_env_presence()  # report presence only, never values
    else:
        claude = None
        model_status = None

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
        partner_names = args.partners or ["Implementation engineer"]
        real = provision_real(home, python, actor, partner_names, args.project_name,
                              claude, port, workspace_tools=bool(args.workspace_tools))
    config = {"schemaVersion": SCHEMA, "createdAt": now(), "port": port,
              "baseUrl": f"http://{LOOPBACK}:{port}", "region": args.region,
              "emailSignin": bool(args.email), "features": features,
              "python": python, "node": node, "uiEnabled": ui_enabled,
              "uiPort": ui_port, "accountName": args.name, "profile": str(home),
              "database": str(db), "log": str(log_path(home)), "real": real}
    write_json(config_path(home), config)
    real_payload_value = None
    if real:
        real_payload_value = {key: real.get(key) for key in
                              ("enabled", "projectId", "projectName", "model",
                               "modelEnv", "claude", "settingsFile", "partners", "checks")
                              if real.get(key) is not None}
        real_payload_value["modelEnvStatus"] = model_status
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
               "real": real_payload_value,
               "next": "start"}
    human = [
        f"已创建隔离预览：{home}",
        f"账号：{args.name}（{actor}）",
        "本地令牌只保存在 account.json（0600），不会打印。",
    ]
    if real:
        names = "、".join(partner["partnerName"] for partner in real["partners"])
        human += [
            f"真实模式：项目 {real['projectName']}，伙伴 {names}",
            f"模型：{REAL_MODEL}；原生 Claude Code：{real['claude']}",
            "模型设置文件只保存凭证引用（model_env=inherit），不保存任何网关地址或令牌。",
            "启动/重启前必须在进程环境中提供 ANTHROPIC_BASE_URL 和 ANTHROPIC_AUTH_TOKEN"
            "（或 ANTHROPIC_API_KEY）；缺少时 start 会拒绝启动。",
        ]
        if not model_status["baseUrlPresent"] or not model_status["tokenSource"]:
            human.append("注意：当前 shell 尚未提供完整模型环境；init 已完成，start 时会再次检查。")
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
             "fallback", "reason", "pairingCodeFile", "state", "error",
             "modelUi", "modelUiReason")
            if ui.get(key) is not None}


def real_payload(config, record, home):
    real = config.get("real")
    if not real:
        return {"enabled": False}
    return {"enabled": True, "mode": "real",
            "projectId": real.get("projectId"),
            "projectName": real.get("projectName"),
            "model": real.get("model"),
            "modelEnv": real.get("modelEnv", MODEL_ENV_MODE),
            "modelEnvStatus": model_env_presence(),
            "settingsFile": real.get("settingsFile"),
            "runnerMode": (record or {}).get("runnerMode", "idle"),
            "partners": [{"partnerId": partner.get("partnerId"),
                          "partnerName": partner.get("partnerName")}
                         for partner in real.get("partners", [])],
            "runners": runners_status(record or {}, home, real)}


def pairing_code(home):
    try:
        return ui_code_path(home).read_text(encoding="utf-8").strip()
    except OSError:
        return None


def want_runners(args, config):
    return bool(config.get("real")) and not getattr(args, "no_runner", False)


def start_missing_runners(record, home, python, real, model_values):
    runners = list(record.get("runners") or [])
    started = []
    try:
        for index, partner in enumerate(real["partners"], 1):
            existing = next((item for item in runners if item.get("index") == index), None)
            state = runner_process_state(existing.get("pid"), home, index) if existing else "missing"
            if state == "unverified":
                raise PreviewError(f"真实 runner {index} 的记录无法验证；不会停止或覆盖它。")
            if state == "verified":
                continue
            started.append(start_runner(home, python, real, partner, model_values))
    except BaseException:
        for runner in started:
            if is_alive(runner["pid"]):
                stop_process(runner["pid"], 5)
        raise
    by_index = {runner["index"]: runner for runner in runners}
    for runner in started:
        by_index[runner["index"]] = runner
    record["runners"] = [by_index[index] for index in sorted(by_index)]
    record["runnerMode"] = "enabled"
    write_json(run_path(home), record)
    return started


def command_start(args):
    home = home_path(args.data_dir)
    with lifecycle_lock(home), add_lock(home), original_web_lock(home):
        require_original_web_stopped(home, "启动预览")
        return _start_locked(home, args)


def _start_locked(home, args):
    if (home / RESTORE_MARKER).exists():
        raise PreviewError("预览目录有一次未完成的恢复；先运行 restore 完成它，再 start")
    config = load_config(home)
    real = config.get("real")
    if real:
        sync_ui_state(home, real)
    record, state = record_state(home)
    if state == "unverified":
        raise PreviewError(
            f"运行记录里的进程 {record.get('pid')} 无法验证属于本预览；"
            "为安全起见不会停止或覆盖它。确认后手动检查/删除 run.json，或换一个 --data-dir。"
        )
    real = config.get("real")
    runners_needed = want_runners(args, config)
    # Fail closed before starting any process if the approved gateway is absent.
    model_values = inherited_model_env() if runners_needed else None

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
        if runners_needed:
            python = backend_python(args.python or config.get("python"))
            start_missing_runners(record, home, python, real, model_values)
        elif real and not record.get("runners"):
            record["runnerMode"] = "disabled"
            write_json(run_path(home), record)
        if real:
            python = backend_python(args.python or config.get("python"))
            ensure_hot_add(record, home, python, model_values, runners_needed)
        payload = {"ok": True, "alreadyRunning": True, "pid": record["pid"],
                   "port": record["port"], "baseUrl": base, "provider": provider,
                   "account": account_summary(home, config),
                   "ui": ui_payload({**ui, "url": ui.get("url") or
                                     (ui.get("baseUrl") if ui.get("enabled") else None)}),
                   "real": real_payload(config, record, home),
                   "hotAdd": hot_add_status(record, home)}
        human = [f"预览已在运行（pid {record['pid']}）：{base}"]
        if ui.get("healthy"):
            human += [f"浏览器界面（最小后备）：{ui.get('baseUrl')}",
                      "配对码见本预览目录的 ui-code 文件；重新 start 会生成新码。"]
        runners = record.get("runners") or []
        if runners:
            human.append(f"真实 runner 运行中：{len(runners)} 个伙伴，模型 {REAL_MODEL}。")
        elif real:
            human.append("真实 runner 未启用（--no-runner 或启动记录为 disabled）。")
        emit(payload, args.json, human)
        return 0
    if state == "dead":
        ui = record.get("ui") or None
        ui_state = ui_process_state(ui.get("pid"), ui.get("port")) if ui else None
        runners = record.get("runners") or []
        runner_states = [(runner, runner_process_state(runner.get("pid"), home, runner.get("index")))
                         for runner in runners]
        hot_entry = record.get("hotAdd") or None
        hot_state = (hot_add_process_state(hot_entry.get("pid"), home)
                     if hot_entry and hot_entry.get("enabled") else None)
        if (ui_state in ("verified", "unverified")
                or hot_state in ("verified", "unverified")
                or any(state_value in ("verified", "unverified")
                       for _, state_value in runner_states)):
            raise PreviewError("后端进程已结束，但界面、热添加控制器或 runner 记录仍存在；"
                               "先运行 stop 清理，或人工核对。")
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
              "log": str(log), "server": str(SERVER), "database": str(database_path(home)),
              "runnerMode": "enabled" if runners_needed else "disabled", "runners": []}
    write_json(run_path(home), record)
    base = record["baseUrl"]
    ui = None
    runners = []
    hot = None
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
        if runners_needed:
            runners = start_runners(home, python, real, model_values)
            record["runners"] = runners
            write_json(run_path(home), record)
        if real:
            hot = start_hot_add(home, python, model_values)
            record["hotAdd"] = hot
            write_json(run_path(home), record)
    except BaseException:
        exit_code = child.poll()
        if hot and hot.get("pid") and is_alive(hot["pid"]):
            stop_process(hot["pid"], 5)
        for runner in runners:
            if runner.get("pid") and is_alive(runner["pid"]):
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
        runner_tail = []
        for index in range(1, len(real.get("partners", [])) + 1 if real else 1):
            runner_tail += tail(partner_log_path(home, index), 10)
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
               "hotAdd": hot_add_status(record, home),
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
    if runners:
        names = "、".join(runner["partnerName"] for runner in runners)
        human.append(f"真实 runner 已启动：{len(runners)} 个（{names}），模型 {REAL_MODEL}。")
    elif real:
        human.append("真实 runner 未启动（--no-runner）。")
    if hot and hot.get("enabled"):
        human.append("热添加控制器已启动；界面新增伙伴无需重启。")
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
    with lifecycle_lock(home), original_web_lock(home):
        require_original_web_stopped(home, "停止预览")
        return _stop_locked(home, args, emit_output=True)


def _stop_locked(home, args, emit_output=True):
    load_config(home)
    record, state = record_state(home)
    if record is None:
        payload = {"ok": True, "stopped": False, "alreadyStopped": True,
                   "portListening": False}
        if emit_output:
            emit(payload, args.json, ["预览没有在运行。"])
        return 0
    if state == "unverified":
        raise PreviewError(
            f"运行记录里的进程 {record.get('pid')} 无法验证属于本预览；"
            "为安全起见没有发送任何信号。确认后手动检查/删除 run.json。"
        )
    ui = record.get("ui") or None
    ui_state = ui_process_state(ui.get("pid"), ui.get("port")) if ui else None
    runners = record.get("runners") or []
    runner_states = [(runner, runner_process_state(runner.get("pid"), home, runner.get("index")))
                     for runner in runners]
    hot_entry = record.get("hotAdd") or None
    hot_state = (hot_add_process_state(hot_entry.get("pid"), home)
                 if hot_entry and hot_entry.get("enabled") else None)
    if hot_state == "unverified":
        raise PreviewError("热添加控制器进程无法验证属于本预览；为安全起见没有停止任何进程")
    if ui_state == "unverified":
        raise PreviewError(
            f"界面进程 {ui.get('pid')} 无法验证属于本预览；"
            "为安全起见没有停止后端或界面。确认后手动检查/删除 run.json。"
        )
    for runner, runner_state in runner_states:
        if runner_state == "unverified":
            raise PreviewError(
                f"真实 runner {runner.get('index')}（pid {runner.get('pid')}）无法验证属于本预览；"
                "为安全起见没有停止任何进程。确认后手动检查/删除 run.json。"
            )
    hot_stopped = False
    if hot_state == "verified":
        if not stop_process(hot_entry["pid"], args.timeout):
            raise PreviewError(f"热添加控制器进程 {hot_entry['pid']} 未能在 {args.timeout:g} 秒内停止")
        hot_stopped = True
    stopped_runners = []
    for runner, runner_state in runner_states:
        if runner_state == "verified":
            if not stop_process(runner["pid"], args.timeout):
                raise PreviewError(
                    f"真实 runner {runner.get('index')} 进程 {runner['pid']} "
                    f"未能在 {args.timeout:g} 秒内停止")
            stopped_runners.append(runner["index"])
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
               "uiStopped": ui_stopped, "runnerStopped": bool(stopped_runners),
               "hotAddStopped": hot_stopped,
               "stoppedRunners": stopped_runners,
               "portListening": port_listening(int(record.get("port", 0)))}
    human = [f"已停止预览进程 {record.get('pid')}。" if state == "verified"
             else "预览进程已不在运行。"]
    if hot_stopped:
        human.append("热添加控制器已停止。")
    if stopped_runners:
        human.append(f"真实 runner 已停止：{len(stopped_runners)} 个。")
    if ui_stopped:
        human.append("界面进程也已停止。")
    if emit_output:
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
              "real": real_payload(config, record or {}, home),
              "hotAdd": hot_add_status(record or {}, home)}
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
    runner_states = runners_status(record, home, config.get("real"))
    hot = hot_add_status(record, home)
    if state == "dead":
        result.update(process=False, healthy=False, pid=record.get("pid"), ui=ui,
                      real=real_payload(config, record, home), hotAdd=hot)
        if ui.get("state") == "unverified" or hot.get("state") == "unverified" or any(
                item.get("state") == "unverified" for item in runner_states):
            result["error"] = "后端已结束，但界面、热添加控制器或真实 runner 无法验证；记录保留。"
        elif ui.get("state") == "verified" or hot.get("state") == "verified" or any(
                item.get("state") == "verified" for item in runner_states):
            result["error"] = "后端已结束，但仍有受管进程在运行；请运行 stop。"
        else:
            run_path(home).unlink(missing_ok=True)
            if ui.get("state") in (None, "dead"):
                ui_code_path(home).unlink(missing_ok=True)
        emit(result, args.json, ["预览未运行。"])
        return 3
    base = record["baseUrl"]
    result.update(process=True, pid=record["pid"], port=record["port"], baseUrl=base,
                  startedAt=record.get("startedAt"), ui=ui,
                  real=real_payload(config, record, home), hotAdd=hot)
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
    runners_enabled = real_enabled and record.get("runnerMode") != "disabled"
    runners_ok = all(item.get("running") for item in runner_states) if runners_enabled else True
    result["ok"] = bool(result.get("healthy")) and (
        not ui.get("enabled") or ui.get("healthy") is True) and runners_ok and (
        not hot.get("enabled") or hot.get("running") is True)
    human = [f"预览 {'健康' if result['ok'] else '异常'}：{base}",
             f"进程：pid {record['pid']}；账号：{account.get('name')}（{account.get('actorId')}）",
             f"数据库：{database_path(home)}"]
    if ui.get("enabled"):
        human.append(f"浏览器界面（最小后备）：{ui.get('url')}（"
                     + ("健康" if ui.get("healthy") else "异常") + "）")
    else:
        human.append("浏览器界面未启用：" + str(ui.get("reason") or "init/start 时关闭"))
    if real_enabled:
        real_config = config["real"]
        names = "、".join(partner["partnerName"] for partner in real_config.get("partners", []))
        human.append(f"真实模式：项目 {real_config.get('projectName')}，伙伴 {names}，"
                     f"模型 {REAL_MODEL}")
        if runners_enabled:
            running = sum(1 for item in runner_states if item.get("running"))
            human.append(f"真实 runner：{running}/{len(runner_states)} 运行中")
        else:
            human.append("真实 runner：本次启动为 --no-runner，未运行")
        env = model_env_presence()
        human.append("模型环境："
                     + ("已继承" if env["baseUrlPresent"] and env["tokenSource"]
                        else "未提供（启动 runner 时会失败关闭）"))
        if hot.get("enabled"):
            human.append("热添加控制器：" + ("运行中" if hot.get("running") else "未运行"))
        else:
            human.append("热添加控制器：不可用（" + str(hot.get("reason", "未启动")) + "）")
    if result.get("error"):
        human.append("错误：" + result["error"])
    emit(result, args.json, human)
    return 0 if result["ok"] else 3


def command_restart(args):
    home = home_path(args.data_dir)
    with lifecycle_lock(home), add_lock(home), original_web_lock(home):
        require_original_web_stopped(home, "重启预览")
        return _restart_locked(home, args)


def _restart_locked(home, args):
    config = load_config(home)
    if want_runners(args, config):
        inherited_model_env()  # fail closed before stopping a working preview
    _stop_locked(home, args, emit_output=False)
    return _start_locked(home, args)


def command_logs(args):
    home = home_path(args.data_dir)
    load_config(home)
    record, _state = record_state(home)
    record = record or {}
    path = Path(record.get("log") or log_path(home))
    lines = tail(path, args.lines)
    ui_path = Path((record.get("ui") or {}).get("log") or ui_log_path(home))
    ui_lines = tail(ui_path, args.lines)
    runner_paths = []
    runner_lines = []
    for runner in record.get("runners") or []:
        runner_path = Path(runner.get("log") or partner_log_path(home, runner.get("index")))
        runner_paths.append(str(runner_path))
        lines_for_runner = tail(runner_path, args.lines)
        runner_lines.append({"index": runner.get("index"),
                             "partnerName": runner.get("partnerName"),
                             "path": str(runner_path), "lines": lines_for_runner})
    human_runner = []
    for item in runner_lines:
        human_runner += [f"== 真实 runner {item['index']} · {item['partnerName']} =="] + (
            item["lines"] if item["lines"] else [f"{item['path']} 还没有内容"])
    emit({"ok": True, "path": str(path), "lines": lines,
          "uiPath": str(ui_path), "uiLines": ui_lines,
          "runnerPaths": runner_paths, "runnerLogs": runner_lines}, args.json,
         (["== 后端日志 =="] + (lines if lines else [f"{path} 还没有内容"])
          + ["== 界面日志 =="] + (ui_lines if ui_lines else [f"{ui_path} 还没有内容"])
          + (human_runner if human_runner else ["== 真实 runner 日志 ==（未启用）"])))


_BACKUP_MODULE = None


def backup_module():
    global _BACKUP_MODULE
    if _BACKUP_MODULE is None:
        spec = importlib.util.spec_from_file_location("preview_backup_module", PREVIEW_BACKUP)
        module = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(module)
        except ImportError as error:
            raise PreviewError(
                "备份/恢复需要 aiohttp 和 PyJWT；请用装有 selfhost/chat/requirements.txt "
                "的虚拟环境运行 preview-release.py") from error
        _BACKUP_MODULE = module
    return _BACKUP_MODULE


def command_backup(args):
    home = home_path(args.data_dir)
    module = backup_module()
    try:
        result = module.create_backup(home, args.output)
    except (module.BackupError, OSError) as error:
        raise PreviewError(str(error)) from error
    emit(result, args.json, [
        f"备份已创建：{result['archive']}",
        f"归档 SHA-256：{result['archiveSha256']}",
        f"账号：{result['account']['name']}（{result['account']['actorId']}）",
        f"群 {result['counts']['rooms']}，消息 {result['counts']['messages']}，"
        f"已完成任务 {result['counts']['completedTasks']}",
        "未包含运行 PID、socket、锁、日志、本地/项目凭据、模型网关环境或活动租约。",
    ])
    return 0


def command_restore(args):
    if not args.data_dir:
        raise PreviewError("restore 需要显式 --data-dir 指定新的恢复目录")
    target = home_path(args.data_dir)
    module = backup_module()
    try:
        result = module.restore_backup(args.archive, target)
    except (module.BackupError, OSError) as error:
        raise PreviewError(str(error)) from error
    reissued = result["reissued"]
    human = [
        f"恢复完成：{result['target']}",
        f"归档 SHA-256：{result['archiveSha256']}",
        f"群 {result['counts']['rooms']}，消息 {result['counts']['messages']}，"
        f"已完成任务 {result['counts']['completedTasks']}",
        f"已重新签发本地账号凭据、manager 凭据 {int(reissued['managerGrant'])} 个、"
        f"runner 凭据 {reissued['runnerGrants']} 个（保留原范围和到期时间）。",
        "未恢复运行进程、socket、活动租约或模型网关环境；运行 start 前请按需设置模型环境。",
        "审计：restore-audit.json；原始备份清单：backup-manifest.json。",
    ]
    if reissued.get("reauthorizationRequired"):
        human.append("有撤销/过期/无法映射的授权未签发；请按原项目授权流程明确重新授权后再启动。")
    emit(result, args.json, human)
    return 0


def command_backup_verify(args):
    module = backup_module()
    try:
        manifest, archive_sha = module.verify_archive(args.archive)
    except (module.BackupError, OSError) as error:
        raise PreviewError(str(error)) from error
    result = {"ok": True, "archive": str(Path(args.archive).resolve()),
              "archiveSha256": archive_sha, **module.summary(manifest)}
    emit(result, args.json, [
        f"备份归档有效：{args.archive}",
        f"SHA-256：{archive_sha}",
        f"格式版本：{manifest.get('formatVersion')}；文件 {len(manifest.get('files', []))} 个",
        f"项目：{(manifest.get('project') or {}).get('projectName')}；"
        f"伙伴：{len(manifest.get('partners') or [])}",
        "所有文件大小与 SHA-256 均已校验。",
    ])
    return 0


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
    init.add_argument("--partner", dest="partners", action="append",
                      help="真实伙伴名称；可重复以配置多个伙伴")
    init.add_argument("--partner-name", dest="partners", action="append",
                      help=argparse.SUPPRESS)
    init.add_argument("--project-name", default="Preview project")
    init.add_argument("--claude", help=f"原生 Claude Code 路径；也可用 {CLAUDE_ENV}")
    init.add_argument("--workspace-tools", action="store_true",
                      help="为 Claude Code 任务启用固定的 artifact.md 本地 MCP 工具")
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
    start.add_argument("--no-runner", action="store_true",
                       help="真实模式只启动后端和界面，不启动 runner（用于配置/界面验证）")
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
    restart.add_argument("--no-runner", action="store_true",
                         help="真实模式不启动 runner")
    restart.set_defaults(handler=command_restart)

    logs = commands.add_parser("logs", parents=[common], help="查看预览日志")
    logs.add_argument("--lines", type=int, default=40)
    logs.set_defaults(handler=command_logs)

    backup = commands.add_parser("backup", parents=[common],
                                 help="为已停止的预览创建可验证本地归档")
    backup.add_argument("--output", required=True)
    backup.set_defaults(handler=command_backup)

    restore = commands.add_parser("restore", parents=[common],
                                  help="把备份恢复到一个新的私有预览目录")
    restore.add_argument("--archive", required=True)
    restore.set_defaults(handler=command_restore)

    verify = commands.add_parser("backup-verify", parents=[common],
                                 help="校验备份归档及其中每个文件")
    verify.add_argument("--archive", required=True)
    verify.set_defaults(handler=command_backup_verify)

    add_partner = commands.add_parser(
        "add-partner", parents=[common],
        help="向运行中的真实预览添加伙伴；可用时立即启动其 runner")
    add_partner.add_argument("--name", required=True)
    add_partner.add_argument("--no-runner", action="store_true",
                             help="只登记伙伴并返回 restartRequired，不读取模型环境、不启动 runner")
    add_partner.set_defaults(handler=command_add_partner)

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
