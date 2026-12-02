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
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SERVER = ROOT / "selfhost" / "chat" / "server.py"
DEFAULT_PORT = 3018
HOME_ENV = "CINDY_PREVIEW_HOME"
PYTHON_ENV = "CINDY_PREVIEW_PYTHON"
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


def backend_env(config):
    env = {key: os.environ[key] for key in ("PATH", "HOME", "LANG", "LC_ALL", "TZ", "TMPDIR",
                                            "SYSTEMROOT", "COMSPEC") if key in os.environ}
    env.update(PYTHONUNBUFFERED="1", PYTHONDONTWRITEBYTECODE="1")
    env["OPEN_CINDY_AUTH_REGION"] = config["region"]
    env["OPEN_CINDY_EMAIL_SIGNUP"] = "0"
    # A preview with a bootstrap account must not inherit production SMTP settings.
    if config.get("emailSignin"):
        for key, value in os.environ.items():
            if key.startswith("OPEN_CINDY_SMTP_"):
                env[key] = value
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


def process_matches(pid, home):
    """Only trust run.json when /proc says this is the server for our database."""
    command = Path("/proc") / str(pid) / "cmdline"
    try:
        raw = command.read_bytes()
    except (FileNotFoundError, PermissionError):
        return is_alive(pid)
    parts = [part.decode("utf-8", "replace") for part in raw.split(b"\0") if part]
    return str(SERVER) in parts and str(database_path(home)) in parts


def running(home):
    record = read_json(run_path(home))
    if not record:
        return None
    pid = record.get("pid")
    if is_alive(pid) and process_matches(pid, home):
        return record
    return None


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
    config = {"schemaVersion": SCHEMA, "createdAt": now(), "port": port,
              "baseUrl": f"http://{LOOPBACK}:{port}", "region": args.region,
              "emailSignin": bool(args.email), "features": features,
              "python": python, "accountName": args.name, "profile": str(home),
              "database": str(db), "log": str(log_path(home))}
    write_json(config_path(home), config)
    payload = {"ok": True, "profile": str(home), "database": str(db),
               "baseUrl": config["baseUrl"], "port": port, "region": args.region,
               "account": {"kind": account["kind"], "actorId": actor, "name": args.name,
                           "email": args.email},
               "features": features, "next": "start"}
    emit(payload, args.json, [
        f"已创建隔离预览：{home}",
        f"账号：{args.name}（{actor}）",
        "本地令牌只保存在 account.json（0600），不会打印。",
        "下一步：start",
    ])


def command_start(args):
    home = home_path(args.data_dir)
    config = load_config(home)
    record = running(home)
    if record:
        base = record["baseUrl"]
        provider = health(base)
        emit({"ok": True, "alreadyRunning": True, "pid": record["pid"],
              "port": record["port"], "baseUrl": base, "provider": provider,
              "account": account_summary(home, config)}, args.json,
             [f"预览已在运行（pid {record['pid']}）：{base}"])
        return 0

    stale = run_path(home)
    if stale.exists():
        stale.unlink()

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
    try:
        provider = health(base, limit=args.timeout)
        me = None
        account = read_json(account_path(home)) or {}
        if account.get("token"):
            me = authenticated_me(base, account["token"])
            if me.get("actor", {}).get("id") != account.get("actorId"):
                raise PreviewError("服务返回的账号与本地记录不一致")
    except BaseException:
        exit_code = child.poll()
        if is_alive(child.pid):
            stop_process(child.pid, 5)
            exit_code = child.poll()
        run_path(home).unlink(missing_ok=True)
        log_tail = tail(log, 20)
        detail = "" if exit_code is None else f"（退出码 {exit_code}）"
        raise PreviewError("服务启动失败" + detail + "。日志末尾：\n" + "\n".join(log_tail))
    payload = {"ok": True, "alreadyRunning": False, "pid": child.pid, "port": port,
               "baseUrl": base, "provider": provider, "log": str(log),
               "authenticated": bool(me), "actorId": (me or {}).get("actor", {}).get("id"),
               "account": account_summary(home, config),
               "webUi": web_ui_state()}
    emit(payload, args.json, [
        f"预览已启动：{base}（pid {child.pid}）",
        f"日志：{log}",
        "健康：/api/auth/providers 和 /v1/me 均已应答。",
        "下一步：status / smoke / logs / stop",
    ])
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
    record = running(home)
    if not record:
        stale = run_path(home)
        if stale.exists():
            stale.unlink()
        emit({"ok": True, "stopped": False, "alreadyStopped": True,
              "portListening": False}, args.json, ["预览没有在运行。"])
        return 0
    pid = record["pid"]
    stopped = stop_process(pid, args.timeout)
    run_path(home).unlink(missing_ok=True)
    if not stopped:
        raise PreviewError(f"进程 {pid} 未能在 {args.timeout:g} 秒内停止")
    payload = {"ok": True, "stopped": True, "pid": pid, "port": record.get("port"),
               "portListening": port_listening(int(record.get("port", 0)))}
    emit(payload, args.json, [f"已停止预览进程 {pid}。"])
    return 0


def command_status(args):
    home = home_path(args.data_dir)
    config = load_config(home)
    record = running(home)
    account = account_summary(home, config)
    result = {"ok": False, "profile": str(home), "database": str(database_path(home)),
              "account": account, "webUi": web_ui_state(),
              "features": config.get("features", {})}
    if not record:
        stale = run_path(home).exists()
        result.update(process=False, healthy=False, staleRunFile=stale)
        if stale:
            run_path(home).unlink(missing_ok=True)
        emit(result, args.json, [f"预览未运行：{home}"])
        return 3
    base = record["baseUrl"]
    result.update(process=True, pid=record["pid"], port=record["port"], baseUrl=base,
                  startedAt=record.get("startedAt"))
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
    result["ok"] = bool(result.get("healthy"))
    human = [f"预览 {'健康' if result['ok'] else '异常'}：{base}",
             f"进程：pid {record['pid']}；账号：{account.get('name')}（{account.get('actorId')}）",
             f"数据库：{database_path(home)}"]
    if result.get("error"):
        human.append("错误：" + result["error"])
    emit(result, args.json, human)
    return 0 if result["ok"] else 3


def command_restart(args):
    home = home_path(args.data_dir)
    load_config(home)
    record = running(home)
    if record:
        stop_process(record["pid"], args.timeout)
        run_path(home).unlink(missing_ok=True)
    return command_start(args)


def command_logs(args):
    home = home_path(args.data_dir)
    load_config(home)
    record = running(home) or {}
    path = Path(record.get("log") or log_path(home))
    lines = tail(path, args.lines)
    emit({"ok": True, "path": str(path), "lines": lines}, args.json,
         lines if lines else [f"{path} 还没有内容"])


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
    init.add_argument("--email", help="改用邮箱账号；服务启动时读取 OPEN_CINDY_SMTP_*")
    init.add_argument("--port", type=int, default=DEFAULT_PORT)
    init.add_argument("--region", choices=("global", "cn"), default="global")
    init.add_argument("--single-speaker", action="store_true")
    init.add_argument("--group-assistant", action="store_true")
    init.add_argument("--group-assistant-device", action="store_true")
    init.set_defaults(handler=command_init)

    start = commands.add_parser("start", parents=[common], help="启动后端并等待健康")
    start.add_argument("--port", type=int)
    start.add_argument("--timeout", type=float, default=25.0)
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
