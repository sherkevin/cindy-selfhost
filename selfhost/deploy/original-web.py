#!/usr/bin/env python3
"""Operator entry point for the original v0.1.150 Web renderer on a self-hosted preview.

This starts the upstream renderer served by this repo's Host, in front of an
existing operator-provisioned preview profile:

  preview-release.py init --real ...   (project, named partners, runner grants)
  server.py bind-email ...             (owner email for the normal sign-in path)

It starts the same Chat Server, supervisor project room and preview runner the
profile already uses, adds a loopback private-CA TLS front for the Host's
self-hosted bridge, and serves the original renderer on a loopback URL.

Credentials:
  * the approved ANTHROPIC_BASE_URL / ANTHROPIC_AUTH_TOKEN (or API_KEY) are copied
    only into each runner child's environment; they never enter argv, files,
    logs, the Chat Server, the TLS proxy or the Host;
  * OPEN_CINDY_SMTP_* values are read from the operator environment and passed
    only to the Chat Server, which uses them for the normal email-code sign-in.
    This tool provides no mail server and no keyring.

Commands:
  start   --profile DIR [--repo DIR] [--room-name NAME] [--link-harness]
  status  --profile DIR [--json]
  pair    --profile DIR [--json]        fresh one-time pairing link
  stop    --profile DIR [--json]
  logs    --profile DIR

Everything is loopback-only; ports are printed and recorded in
<profile>/original-web/state.json (0600).
"""
import argparse
import contextlib
import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import signal
import socket
import sqlite3
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows entry points are out of scope
    fcntl = None

SCHEMA = 1
STATE_DIR = "original-web"
STATE_FILE = "state.json"
LINKS_FILE = "partner-links.json"
RUNNER_STATUS_FILE = "runner-status.json"
SMTP_KEYS = ("OPEN_CINDY_SMTP_HOST", "OPEN_CINDY_SMTP_PORT", "OPEN_CINDY_SMTP_FROM",
             "OPEN_CINDY_SMTP_MODE", "OPEN_CINDY_SMTP_USER", "OPEN_CINDY_SMTP_PASSWORD")
MODEL_KEYS = ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY")
MEDIA_KEYS = ("OPEN_CINDY_S3_ENDPOINT", "OPEN_CINDY_S3_BUCKET", "OPEN_CINDY_S3_ACCESS_KEY",
              "OPEN_CINDY_S3_SECRET_KEY", "OPEN_CINDY_S3_REGION", "OPEN_CINDY_S3_CA_FILE",
              "OPEN_CINDY_MEDIA_QUOTA_BYTES", "OPEN_CINDY_MEDIA_BASE")
BASE_ENV_KEYS = ("PATH", "HOME", "LANG", "LC_ALL", "TZ", "TMPDIR", "SYSTEMROOT", "COMSPEC",
                 "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "PYTHONPATH")


LOCK_TIMEOUT = float(os.environ.get("CINDY_ORIGINAL_WEB_LOCK_TIMEOUT") or "120")


class LauncherError(Exception):
    def __init__(self, message, diagnostics=None):
        super().__init__(message)
        self.diagnostics = diagnostics or []


def links_path(profile):
    return Path(profile) / STATE_DIR / LINKS_FILE


def runner_status_path(profile):
    return Path(profile) / STATE_DIR / RUNNER_STATUS_FILE


def partner_capabilities_path(profile):
    return Path(profile) / STATE_DIR / "partner-capabilities.json"


def partner_model(profile, actor_id, default):
    try:
        data = read_json(partner_capabilities_path(profile), {}) or {}
        chain = data.get(actor_id, {}).get("modelChain")
        for route in chain if isinstance(chain, list) else []:
            if isinstance(route, dict) and route.get("harness") == "claude":
                model = route.get("model")
                if isinstance(model, str) and 0 < len(model) <= 256:
                    return model
    except Exception:
        pass
    return default


def read_links(profile):
    data = read_json(links_path(profile), None)
    return data if isinstance(data, dict) and isinstance(data.get("links"), list) else {"schemaVersion": 1, "links": []}


def write_links(profile, data):
    write_json(links_path(profile), {"schemaVersion": 1, "links": data.get("links", [])})


def runner_status_for(state_data):
    runners = {}
    for record in state_data.get("processes") or []:
        if record.get("label", "").startswith("runner-") and record.get("partnerId"):
            runners[record["partnerId"]] = {"pid": record.get("pid"),
                                            "startTime": record.get("startTime"),
                                            "runnerIndex": record.get("runnerIndex"),
                                            "model": record.get("model"),
                                            "grantId": record.get("grantId"),
                                            "configPath": record.get("configPath")}
    return {"schemaVersion": 1, "updatedAt": now(), "runners": runners}


def write_runner_status(profile, state_data):
    write_json(runner_status_path(profile), runner_status_for(state_data))


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def base_env():
    return {key: os.environ[key] for key in BASE_ENV_KEYS if os.environ.get(key)}


def model_env():
    """The two approved model references, or a diagnostic; never printed."""
    base = (os.environ.get("ANTHROPIC_BASE_URL") or "").strip()
    token_key = next((key for key in ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY")
                      if (os.environ.get(key) or "").strip()), None)
    if not base or not token_key:
        return None, ('真实 runner 需要从调用环境继承 ANTHROPIC_BASE_URL 和 '
                      'ANTHROPIC_AUTH_TOKEN（或 ANTHROPIC_API_KEY）；本工具不写凭证文件。')
    return {"ANTHROPIC_BASE_URL": base, token_key: os.environ[token_key].strip()}, None


def smtp_env():
    """SMTP settings for the Chat Server's normal email-code sign-in. No sink is started."""
    values = {key: os.environ[key] for key in SMTP_KEYS if os.environ.get(key) is not None}
    missing = [key for key in ("OPEN_CINDY_SMTP_HOST", "OPEN_CINDY_SMTP_PORT",
                               "OPEN_CINDY_SMTP_FROM") if not values.get(key)]
    if missing:
        raise LauncherError(
            "自建邮箱验证码登录需要真实的 SMTP 投递配置；缺少 " + "、".join(missing) + "。",
            ["请在前台设置 OPEN_CINDY_SMTP_HOST、OPEN_CINDY_SMTP_PORT、OPEN_CINDY_SMTP_FROM，"
             "并按邮件服务补 OPEN_CINDY_SMTP_MODE（starttls/tls/loopback）、"
             "OPEN_CINDY_SMTP_USER、OPEN_CINDY_SMTP_PASSWORD，再用同一个 python 启动本工具。",
             "本工具不创建测试邮件服务，也不把 SMTP 设置写入磁盘或日志。"])
    mode = values.get("OPEN_CINDY_SMTP_MODE", "starttls")
    if mode not in ("starttls", "tls", "loopback"):
        raise LauncherError("OPEN_CINDY_SMTP_MODE 必须是 starttls、tls 或 loopback。")
    if mode == "loopback" and not re.fullmatch(r"127\.0\.0\.1|::1|localhost", values["OPEN_CINDY_SMTP_HOST"]):
        raise LauncherError("loopback SMTP 只接受回环地址。")
    return values


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def write_json(path, value, mode=0o600):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + secrets.token_hex(4) + ".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, sort_keys=True)
        stream.write("\n")
    os.replace(temporary, path)


def ensure_private(path):
    path = Path(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def port_free(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def process_start_time(pid):
    """Return the Linux start time only for a live process, including names containing spaces."""
    try:
        fields = Path(f"/proc/{int(pid)}/stat").read_text().rsplit(") ", 1)[1].split()
        return None if fields[0] in ("Z", "X") else fields[19]
    except (OSError, TypeError, ValueError, IndexError):
        return None


def pid_alive(pid, start_time):
    """A recorded PID is usable only when its non-empty start time still matches."""
    return isinstance(pid, int) and pid > 0 and bool(start_time) and process_start_time(pid) == start_time


def process_argv(pid):
    try:
        raw = Path(f"/proc/{int(pid)}/cmdline").read_bytes()
    except (OSError, TypeError, ValueError):
        return None
    return [part.decode("utf-8", "replace") for part in raw.split(b"\0") if part]


def runner_identity_ok(pid, start_time, config_path):
    """The live process must be this runner: matching launch record and its own config argument."""
    if not pid_alive(pid, start_time) or not config_path:
        return False
    argv = process_argv(pid)
    if not argv:
        return False
    positions = [index for index, token in enumerate(argv) if token == "--config"]
    if len(positions) != 1 or positions[0] + 1 >= len(argv):
        return False
    try:
        return Path(argv[positions[0] + 1]).resolve() == Path(config_path).resolve()
    except OSError:
        return False


@contextlib.contextmanager
def file_lock(path, label, timeout=None):
    if fcntl is None:
        raise LauncherError("当前平台没有受支持的文件锁；拒绝执行并发敏感的预览操作。")
    path = Path(path)
    ensure_private(path.parent)
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    deadline = time.monotonic() + (LOCK_TIMEOUT if timeout is None else timeout)
    try:
        while True:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise LauncherError(f"另一个{label}操作正在进行；请稍后重试。",
                                        ["同一 profile 的 start/stop/restart/add-partner/link-partner "
                                         "都必须经过同一把文件锁。"])
                time.sleep(0.05)
        yield
    finally:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)


def lifecycle_lock(profile):
    return file_lock(Path(profile) / "lifecycle.lock", "预览生命周期")


def add_lock(profile):
    root = ensure_private(Path(profile) / "runner" / "partners")
    return file_lock(root / ".add.lock", "伙伴添加")


def tail(path, limit=30):
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(lines[-limit:])
    except OSError:
        return ""


def http_json(url, *, method="GET", body=None, headers=None, context=None, timeout=15):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method,
        headers={"content-type": "application/json", **(headers or {})})
    with urllib.request.urlopen(request, timeout=timeout, context=context) as response:
        return json.loads(response.read().decode("utf-8"))


def wait_http(url, *, timeout, child=None, log_path=None, context=None):
    deadline = time.time() + timeout
    while True:
        if child is not None and child.poll() is not None:
            raise LauncherError(f"进程在监听 {url} 前退出（code {child.returncode}）。",
                                [tail(log_path or "")])
        try:
            with urllib.request.urlopen(url, timeout=3, context=context) as response:
                if response.status < 500:
                    return
        except (urllib.error.URLError, OSError, ValueError):
            pass
        if time.time() > deadline:
            raise LauncherError(f"等待 {url} 超时（{timeout}s）。", [tail(log_path or "")])
        time.sleep(0.25)


def tls_context(ca_path):
    context = ssl.create_default_context(cafile=str(ca_path))
    context.check_hostname = False
    return context


def harness_path(repo):
    key = {"Linux": "linux-x64", "Darwin": "darwin-arm64" if platform.machine() in ("arm64", "aarch64") else "darwin-x64",
           "Windows": "win32-x64"}.get(platform.system())
    if not key:
        return None
    name = "claude.exe" if platform.system() == "Windows" else "claude"
    return Path(repo) / "apps" / "claude-code-bin" / key / name


def link_harness(repo, claude):
    target = harness_path(repo)
    if target is None:
        raise LauncherError("无法识别平台以放置启动检查所需的引擎链接。")
    if target.exists():
        return target
    claude = Path(claude)
    if not claude.is_file():
        raise LauncherError(f"预览 runner 的原生 Claude 不存在：{claude}")
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.symlink(claude, target)
    return target


def certs(state):
    certs_dir = ensure_private(state / "certs")
    ca_key, ca_pem = certs_dir / "ca.key", certs_dir / "ca.pem"
    server_key, server_pem = certs_dir / "server.key", certs_dir / "server.pem"
    # Reuse a valid pair; renew both at least a week before expiry. Every OpenSSL child
    # gets only the clean environment (never model or SMTP credentials).
    if (ca_pem.is_file() and server_pem.is_file() and server_key.is_file()
            and all(subprocess.run(["openssl", "x509", "-in", str(pem), "-noout", "-checkend", "604800"],
                                   env=base_env(), capture_output=True).returncode == 0
                    for pem in (ca_pem, server_pem))):
        return ca_pem, server_pem, server_key
    for path in (ca_key, ca_pem, server_key, server_pem, certs_dir / "server.csr",
                 certs_dir / "san.cnf", certs_dir / "ca.srl"):
        try:
            path.unlink()
        except OSError:
            pass
    commands = [
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(ca_key),
         "-out", str(ca_pem), "-days", "365", "-subj", "/CN=Cindy Original Web CA"],
        ["openssl", "req", "-newkey", "rsa:2048", "-nodes", "-keyout", str(server_key),
         "-out", str(certs_dir / "server.csr"), "-subj", "/CN=127.0.0.1"],
    ]
    for command in commands:
        subprocess.run(command, check=True, capture_output=True, env=base_env())
    san = certs_dir / "san.cnf"
    san.write_text("subjectAltName=IP:127.0.0.1,DNS:localhost\n", encoding="ascii")
    subprocess.run(["openssl", "x509", "-req", "-in", str(certs_dir / "server.csr"),
                    "-CA", str(ca_pem), "-CAkey", str(ca_key), "-CAcreateserial",
                    "-out", str(server_pem), "-days", "365", "-extfile", str(san)],
                   check=True, capture_output=True, env=base_env())
    for path in (ca_key, server_key, certs_dir / "server.csr", certs_dir / "ca.srl"):
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    for path in (ca_pem, server_pem):
        os.chmod(path, 0o644)
    return ca_pem, server_pem, server_key


def spawn_detached(command, *, cwd, env, log_path):
    log_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    os.chmod(log_path, 0o600)
    try:
        return subprocess.Popen(command, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL,
                                stdout=descriptor, stderr=subprocess.STDOUT,
                                start_new_session=(os.name != "nt"), close_fds=True)
    finally:
        os.close(descriptor)


def stop_pids(records):
    """Stop only PIDs whose start time still matches what this launcher recorded."""
    remaining = []
    for record in records:
        pid, start = record.get("pid"), record.get("startTime")
        if not pid_alive(pid, start):
            continue
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            continue
        remaining.append(record)
    deadline = time.time() + 10
    while remaining and time.time() < deadline:
        remaining = [record for record in remaining if pid_alive(record["pid"], record["startTime"])]
        if remaining:
            time.sleep(0.2)
    for record in remaining:
        if pid_alive(record["pid"], record["startTime"]):
            try:
                os.kill(record["pid"], signal.SIGKILL)
            except OSError:
                pass
    time.sleep(0.2)
    return [record for record in records if pid_alive(record["pid"], record["startTime"])]


def load_profile(profile):
    profile = Path(profile).resolve()
    if (profile / ".restore-in-progress.json").exists():
        raise LauncherError("该项目尚未恢复完成，请使用同一归档完成 restore 后重试。")
    config = read_json(profile / "config.json")
    if not config:
        raise LauncherError(f"找不到预览 profile 配置：{profile / 'config.json'}",
                            ["先用集成检出的 selfhost/deploy/preview-release.py init --real ... 创建 profile。"])
    account = read_json(profile / "account.json") or {}
    real = config.get("real") or {}
    if not real.get("enabled") or not real.get("partners"):
        raise LauncherError("该 profile 不是真实预览（缺少 project/partners/runner 授权）。",
                            ["使用 preview-release.py init --real --partner ... 重建 profile。"])
    return profile, config, account, real


def check_email_binding(profile, config, account):
    database = Path(config["database"])
    actor = account.get("actorId")
    if not actor or not database.is_file():
        raise LauncherError("预览 profile 的账号或数据库缺失。")
    connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    try:
        row = connection.execute("SELECT email FROM login_emails WHERE actor=?", (actor,)).fetchone()
    finally:
        connection.close()
    if not row:
        raise LauncherError(
            "owner 账号还没有绑定邮箱，原版 Web 登录页无法收到验证码。",
            [f"运行：{sys.executable} {Path(__file__).resolve().parents[1] / 'chat/server.py'} "
             f"--db {database} bind-email {actor} <operator-email>",
             "绑定后重新执行 original-web.py start。邮箱只用于正常验证码登录，不写入本工具状态。"])
    return row[0]


def create_or_find_room(profile, config, real):
    """Use the existing supervisor route: list the project's rooms, create one if empty."""
    manager = Path(real.get("managerTokenFile") or "")
    if not manager.is_file():
        raise LauncherError("缺少项目 manager 令牌，无法读取/创建项目房间。",
                            ["如为恢复目录，请核对 restore-audit.json 并由操作员明确重新授权。",
                             "参见 selfhost/docs/PREVIEW-BACKUP.zh-CN.md 的管理角色、期限和令牌文件说明。"])
    token = manager.read_text(encoding="utf-8").strip()
    base = f"http://127.0.0.1:{config['port']}"
    project = real["projectId"]
    headers = {"authorization": "Bearer " + token}
    rooms = http_json(f"{base}/selfhost/v1/projects/{project}/rooms", headers=headers)
    if isinstance(rooms, dict):
        rooms = rooms.get("items") or rooms.get("rooms") or []
    if rooms:
        first = rooms[0]
        room_id = first.get("id") or first.get("roomId")
        name = first.get("name") or "Project room"
        if room_id:
            return {"roomId": room_id, "name": name, "created": False}
    partners = [partner["partnerId"] for partner in real["partners"]]
    name = getattr(create_or_find_room, "room_name", "Project room")
    result = http_json(f"{base}/selfhost/v1/projects/{project}/rooms", method="POST",
        headers=headers, body={"operationId": "original-web-room-" + secrets.token_hex(8),
                               "name": name, "memberIds": partners, "leaderId": partners[0]})
    return {"roomId": result["roomId"], "name": name, "created": True}


def _start_local_mode(args):
    """Start the original renderer for an empty profile with no Cindy account.

    This is the normal Web entry's local-mode path: Host owns one local owner
    database, the renderer begins at its clickable first-run guide, and no cloud
    endpoint, email, SMTP or operator credential is required.
    """
    profile = Path(args.profile).resolve()
    ensure_private(profile)
    if (profile / "run.json").exists():
        raise LauncherError("请先用 preview-release.py stop --data-dir 停止此 profile 的后备入口。")
    repo = Path(args.repo).resolve() if args.repo else Path(__file__).resolve().parents[2]
    backend = Path(args.backend_repo).resolve() if args.backend_repo else repo
    renderer = repo / "apps/desktop/.vite/renderer/main_window/index.html"
    host_main = repo / "apps/host/src/main.ts"
    tsx = repo / "node_modules/tsx"
    node = shutil.which("node")
    problems = []
    catalog = Path(args.local_model_catalog).resolve() if getattr(args, 'local_model_catalog', None) else None
    if catalog and not catalog.is_file():
        problems.append("本地模型目录文件不存在，请检查 --local-model-catalog。")
    if not renderer.is_file():
        problems.append("原版渲染器未构建：运行 pnpm --filter desktop exec vite build --config vite.renderer.config.ts。")
    if not host_main.is_file() or not tsx.exists():
        problems.append("Host 源码或 node_modules/tsx 缺失：安装固定工作区依赖。")
    if not node:
        problems.append("找不到 Node 18+。")
    vec = os.environ.get("CINDY_HOST_SQLITE_VEC_PATH", "").strip()
    if vec and not Path(vec).is_file():
        problems.append(f"CINDY_HOST_SQLITE_VEC_PATH 不存在：{vec}")
    if problems:
        raise LauncherError("原版 Web 本地模式的运行时前提不满足。", problems)
    state = ensure_private(profile / STATE_DIR)
    if (state / STATE_FILE).is_file():
        existing = read_json(state / STATE_FILE)
        live = [record for record in (existing.get("processes") or []) if pid_alive(record.get("pid"), record.get("startTime"))]
        if live:
            raise LauncherError("这个 profile 的原版 Web 入口已在运行。",
                                ["用 original-web.py status 查看，或先 stop。"])
    host_profile = ensure_private(state / "host-profile")
    endpoint_dir = ensure_private(state / "endpoints")
    logs = ensure_private(state / "logs")
    host_port = free_port()
    manifest = json.dumps({"authApiBaseUrl": "https://127.0.0.1:9"})
    for name in ("endpoint.global.json", "endpoint.json"):
        (endpoint_dir / name).write_text(manifest, encoding="utf-8")
    host_env = {**base_env(), "PATH": f"{Path(node).parent}{os.pathsep}{os.environ.get('PATH','')}",
                "CINDY_HOST_LOCAL_MODE": "1", "XDT_DISABLE_MODELS_FETCH": "1",
                "CINDY_HOST_DATA_DIR": str(host_profile),
                "CINDY_HOST_APP_DATA_DIR": str(state / "host-app-data"),
                "CINDY_HOST_ENDPOINT_DIR": str(endpoint_dir),
                "CINDY_HOST_REGION": "global", "CINDY_HOST_PORT": str(host_port)}
    # Reuse the Host's product catalog loader. A directory of model names
    # never substitutes for a connected provider or transfers a credential.
    host_env["CINDY_LOCAL_PROVIDER_PYTHON"] = sys.executable
    # The external Host bundle has no selfhost/ tree. Use this launcher's installed runtime.
    host_env["CINDY_LOCAL_PROVIDER_RUNTIME_DIR"] = str(Path(__file__).resolve().parent)
    if catalog:
        host_env["XDT_MODELS_PATH"] = str(catalog)
    if vec:
        host_env["CINDY_HOST_SQLITE_VEC_PATH"] = vec
    processes = []
    host = None
    try:
        host = spawn_detached([node, "--import", "tsx",
                               "--import", "./apps/host/src/loaders/register-raw.mjs",
                               "apps/host/src/main.ts", "serve"],
                              cwd=repo, env=host_env, log_path=logs / "host.log")
        processes.append({"pid": host.pid, "startTime": process_start_time(host.pid), "label": "host"})
        wait_http(f"http://127.0.0.1:{host_port}/health", timeout=600, child=host,
                  log_path=logs / "host.log")
        token = (host_profile / "host-api-token").read_text(encoding="utf-8").strip()
        pair = http_json(f"http://127.0.0.1:{host_port}/web/pair", method="POST",
                         headers={"authorization": "Bearer " + token})
        root = f"http://127.0.0.1:{host_port}/"
        record_data = {"schemaVersion": SCHEMA, "startedAt": now(), "localMode": True,
                       "profile": str(profile), "repo": str(repo),
                       "urls": {"root": root}, "ports": {"host": host_port},
                       "room": None, "email": None, "model": None,
                       "processes": processes, "logs": str(logs)}
        write_json(state / STATE_FILE, record_data)
        write_json(state / "pair.json", {"pairUrl": root + "#pair=" + pair["code"], "createdAt": now()})
        emit({"ok": True, "localMode": True, "profile": str(profile), "urls": {"root": root},
              "pairUrl": root + "#pair=" + pair["code"], "ports": {"host": host_port},
              "processes": processes, "logs": str(logs)}, args.json,
             [f"原版 Web 本地模式已启动：{root}",
              "点击页面上的“进入本地模式（离线）”进入首次引导；不需要 Cindy 账号或云登录。",
              "在首次引导的模型步骤连接自己的供应商。目录文件只提供模型信息，不授予连接权限。",
              f"状态：original-web.py status --profile {profile}；停止：original-web.py stop --profile {profile}"])
        return 0
    except BaseException:
        stopped = stop_pids(processes)
        try:
            (state / STATE_FILE).unlink()
        except OSError:
            pass
        raise
def command_start(args):
    profile = Path(args.profile).resolve()
    with lifecycle_lock(profile), add_lock(profile):
        return _command_start_locked(args)


def _command_start_locked(args):
    if getattr(args, "local_mode", False):
        return _start_local_mode(args)
    profile, config, account, real = load_profile(args.profile)
    if (profile / "run.json").exists():
        raise LauncherError("请先用 preview-release.py stop --data-dir 停止此项目的后备入口。")
    repo = Path(args.repo).resolve() if args.repo else Path(__file__).resolve().parents[2]
    backend = Path(args.backend_repo).resolve() if args.backend_repo else repo
    renderer = repo / "apps/desktop/.vite/renderer/main_window/index.html"
    chat_server = backend / "selfhost/chat/server.py"
    preview_agent = backend / "selfhost/runner/preview_agent.py"
    host_main = repo / "apps/host/src/main.ts"
    tsx = repo / "node_modules/tsx"
    node = shutil.which("node")
    python = config.get("python") or sys.executable
    problems = []
    if not renderer.is_file():
        problems.append("原版渲染器未构建：运行 pnpm --filter desktop exec vite build --config vite.renderer.config.ts。")
    if not chat_server.is_file() or not preview_agent.is_file():
        problems.append("后端仓库缺少 selfhost/chat/server.py 或 selfhost/runner/preview_agent.py"
                        "（集成发布时通常与 --repo 相同）。")
    if not host_main.is_file() or not tsx.exists():
        problems.append("Host 源码或 node_modules/tsx 缺失：安装固定工作区依赖。")
    if not node:
        problems.append("找不到 Node 18+。")
    if not shutil.which("openssl"):
        problems.append("找不到 openssl：需要它为回环 HTTPS 桥生成证书。")
    if problems:
        raise LauncherError("原版 Web 入口的运行时前提不满足。", problems)
    claude = Path(real.get("claude") or "")
    harness = harness_path(repo)
    if harness is None or not harness.is_file():
        if args.link_harness:
            link_harness(repo, claude)
        else:
            raise LauncherError(
                "原版渲染器启动检查需要一个本机引擎二进制。",
                [f"运行本工具时加 --link-harness（会把现有原生 Claude 链接到 {harness}），"
                 "或手动创建同一链接；不复制或重打包二进制。"])
    model, model_error = model_env()
    if model_error:
        raise LauncherError("真实 runner 的模型环境缺失。", [model_error])
    smtp = smtp_env()
    email = check_email_binding(profile, config, account)

    state = ensure_private(profile / STATE_DIR)
    if (state / STATE_FILE).is_file():
        existing = read_json(state / STATE_FILE)
        live = [record for record in (existing.get("processes") or []) if pid_alive(record.get("pid"), record.get("startTime"))]
        if live:
            raise LauncherError("这个 profile 的原版 Web 入口已在运行。",
                                ["用 original-web.py status 查看，或先 stop。"])
    if not port_free(int(config["port"])):
        raise LauncherError(f"profile 配置的后端端口 {config['port']} 已被占用。",
                            ["用一个空闲端口重新运行 preview-release.py init，"
                             "或者先停止占用该端口的旧进程。"])
    ensure_private(state / "logs")
    ca_pem, server_pem, server_key = certs(state)
    chat_port = int(config["port"])
    endpoint_file = state / "browser-port.json"
    saved_port = read_json(endpoint_file)
    if saved_port is None:
        host_port = free_port()
        while host_port == chat_port:
            host_port = free_port()
    else:
        host_port = saved_port.get("port") if isinstance(saved_port, dict) else None
        if type(host_port) is not int or not 0 < host_port < 65536 or host_port == chat_port:
            raise LauncherError(f"已保存的浏览器端口无效：{endpoint_file}")
        if not port_free(host_port):
            raise LauncherError(f"已保存的原版网页端口 {host_port} 被占用。",
                                ["释放该端口后重新 start，即可沿用原房间书签。"])
    tls_port = free_port()
    while tls_port in (host_port, chat_port):
        tls_port = free_port()
    endpoint_dir = ensure_private(state / "endpoints")
    manifest = json.dumps({"authApiBaseUrl": f"https://127.0.0.1:{tls_port}"})
    (endpoint_dir / "endpoint.global.json").write_text(manifest, encoding="utf-8")
    (endpoint_dir / "endpoint.json").write_text(manifest, encoding="utf-8")
    host_profile = ensure_private(state / "host-profile")
    logs = state / "logs"
    processes = []
    started = []

    def record(child, label, extra=None):
        entry = {"pid": child.pid, "startTime": process_start_time(child.pid), "label": label,
                 **(extra or {})}
        processes.append(entry)
        started.append(child)
        return entry

    try:
        media = {key: os.environ[key] for key in MEDIA_KEYS if os.environ.get(key)}
        if media.get("OPEN_CINDY_S3_ENDPOINT") and "OPEN_CINDY_MEDIA_BASE" not in media:
            media["OPEN_CINDY_MEDIA_BASE"] = f"https://127.0.0.1:{tls_port}"
        chat_env = {**base_env(), **smtp, **media, "OPEN_CINDY_AUTH_REGION": config.get("region", "global"),
                    "PYTHONUNBUFFERED": "1", "PYTHONDONTWRITEBYTECODE": "1"}
        chat = spawn_detached([python, str(chat_server), "--db", str(config["database"]),
                               "serve", "--port", str(config["port"])],
                              cwd=chat_server.parent, env=chat_env, log_path=logs / "chat.log")
        record(chat, "chat")
        wait_http(f"http://127.0.0.1:{config['port']}/api/auth/providers", timeout=60,
                  child=chat, log_path=logs / "chat.log")
        proxy = spawn_detached([python, str(Path(__file__).resolve()), "proxy",
                                "--listen", str(tls_port), "--target", str(config["port"]),
                                "--cert", str(server_pem), "--key", str(server_key)],
                               cwd=repo, env=base_env(), log_path=logs / "proxy.log")
        record(proxy, "tls-proxy")
        wait_http(f"https://127.0.0.1:{tls_port}/api/auth/providers", timeout=30,
                  child=proxy, log_path=logs / "proxy.log", context=tls_context(ca_pem))
        runners = []
        pending = set()
        restored = (profile / "restore-audit.json").is_file()
        grants = {}
        for partner in real.get("partners", []):
            row = _grant_for_token(config["database"], real.get("projectId"),
                                   partner.get("partnerId"),
                                   _token_from_file(partner.get("tokenFile") or ""))
            grants[partner.get("partnerId")] = row[0] if row else None
        for partner in real["partners"]:
            index = partner["index"]
            if restored and not Path(partner["tokenFile"]).is_file():
                pending.add(partner["partnerId"])
                continue
            for key in ("runnerConfig", "tokenFile", "stateDir"):
                path = Path(partner.get(key) or "")
                if key == "stateDir":
                    if not path.is_dir():
                        raise LauncherError(f"runner {index} 缺少状态目录：{path}")
                elif not path.is_file():
                    raise LauncherError(f"runner {index} 缺少 {key}：{path}")
            if not Path(partner.get("receipt") or "").parent.is_dir():
                raise LauncherError(f"runner {index} 的日志目录不存在。")
            runner_env = {**base_env(), **model, "PYTHONUNBUFFERED": "1",
                          "PYTHONDONTWRITEBYTECODE": "1"}
            child = spawn_detached([python, str(preview_agent), "--config", partner["runnerConfig"],
                                    "--token-file", partner["tokenFile"], "--state", partner["stateDir"],
                                    "--receipt", partner["receipt"]],
                                   cwd=backend, env=runner_env, log_path=logs / f"runner-{index}.log")
            record(child, f"runner-{index}", {"partnerId": partner["partnerId"],
                                              "runnerIndex": partner.get("index", index),
                                              "model": real.get("model"),
                                              "grantId": grants.get(partner["partnerId"]),
                                              "configPath": partner.get("runnerConfig")})
            runners.append({"partnerId": partner["partnerId"], "partnerName": partner["partnerName"],
                            "pid": child.pid, "index": index})
        time.sleep(0.5)
        for child, runner in zip(started[2:], runners):
            index = runner["index"]
            if child.poll() is not None:
                raise LauncherError(f"runner {index} 启动后立即退出。", [tail(logs / f"runner-{index}.log")])
        room = create_or_find_room(profile, config, real)
        catalog_model = real.get("model")
        catalog = json.dumps([{"harness": "claude",
                               "providerId": os.environ.get("CINDY_WEB_PREVIEW_PROVIDER") or "operator",
                               "providerName": os.environ.get("CINDY_WEB_PREVIEW_PROVIDER_NAME") or
                                                    os.environ.get("CINDY_WEB_PREVIEW_PROVIDER") or "operator",
                               "model": catalog_model}])
        host_ca = ca_pem
        if media.get("OPEN_CINDY_S3_CA_FILE"):
            host_ca = state / "host-ca.pem"
            host_ca.write_bytes(ca_pem.read_bytes() + b"\n" + Path(media["OPEN_CINDY_S3_CA_FILE"]).read_bytes())
            host_ca.chmod(0o600)
        host_env = {**base_env(), "PATH": f"{Path(node).parent}{os.pathsep}{os.environ.get('PATH','')}",
                    "CINDY_HOST_DATA_DIR": str(host_profile),
                    "CINDY_HOST_APP_DATA_DIR": str(state / "host-app-data"),
                    "CINDY_HOST_ENDPOINT_DIR": str(endpoint_dir),
                    "CINDY_HOST_REGION": config.get("region", "global"),
                    "CINDY_HOST_PORT": str(host_port),
                    "CINDY_HOST_OWNER": "original-web",
                    "CINDY_SELFHOST_WEB_ORIGIN": f"https://127.0.0.1:{tls_port}",
                    "CINDY_SELFHOST_BOT_CATALOG": catalog,
                    "CINDY_SELFHOST_PARTNER_LINKS": str(links_path(profile)),
                    "CINDY_SELFHOST_RUNNER_STATUS": str(runner_status_path(profile)),
                    "CINDY_SELFHOST_PARTNER_CAPABILITIES": str(partner_capabilities_path(profile)),
                    "CINDY_SELFHOST_PROFILE_DIR": str(profile),
                    "CINDY_SELFHOST_PROJECT_ID": str(real.get("projectId") or ""),
                    "CINDY_SELFHOST_DB": str(config.get("database") or ""),
                    "CINDY_SELFHOST_PYTHON": str(python),
                    "CINDY_SELFHOST_WORKTREE_CLI": str(backend / "selfhost" / "chat" / "worktree.py"),
                    "CINDY_SELFHOST_APPROVED_MODEL": str(real.get("model") or ""),
                    **({"CINDY_SELFHOST_IMPORT_DIR": os.environ["CINDY_SELFHOST_IMPORT_DIR"]}
                       if os.environ.get("CINDY_SELFHOST_IMPORT_DIR") else {}),
                    **({"CINDY_HOST_IMPORT_FAIL_PLAN": "1"}
                       if os.environ.get("CINDY_HOST_IMPORT_FAIL_PLAN") == "1" else {}),
                    **({"CINDY_HOST_IMPORT_FAIL_LINK": "1"}
                       if os.environ.get("CINDY_HOST_IMPORT_FAIL_LINK") == "1" else {}),
                    **({"CINDY_HOST_IMPORT_PAUSE_MS": os.environ["CINDY_HOST_IMPORT_PAUSE_MS"]}
                       if os.environ.get("CINDY_HOST_IMPORT_PAUSE_MS") else {}),
                    **({"CINDY_HOST_IMPORT_REVOKE_AFTER_LINK": "1"}
                       if os.environ.get("CINDY_HOST_IMPORT_REVOKE_AFTER_LINK") == "1" else {}),
                    **({"CINDY_WORKTREE_TEST_PAUSE_MS": os.environ["CINDY_WORKTREE_TEST_PAUSE_MS"]}
                       if os.environ.get("CINDY_WORKTREE_TEST_PAUSE_MS") else {}),
                    "NODE_EXTRA_CA_CERTS": str(host_ca)}
        host_entry = os.environ.get("CINDY_SELFHOST_HOST_ENTRY") or "apps/host/src/main.ts"
        host = spawn_detached([node, "--import", "tsx",
                               "--import", "./apps/host/src/loaders/register-raw.mjs",
                               host_entry, "serve"],
                              cwd=repo, env=host_env, log_path=logs / "host.log")
        record(host, "host")
        # Cold TypeScript imports on shared storage can outlast four minutes.
        wait_http(f"http://127.0.0.1:{host_port}/health", timeout=600, child=host,
                  log_path=logs / "host.log")
        token = (host_profile / "host-api-token").read_text(encoding="utf-8").strip()
        health = http_json(f"http://127.0.0.1:{host_port}/health",
                           headers={"authorization": "Bearer " + token})
        pair = http_json(f"http://127.0.0.1:{host_port}/web/pair", method="POST",
                         headers={"authorization": "Bearer " + token})
        root = f"http://127.0.0.1:{host_port}/"
        room_url = f"{root}#/bots/groups/{room['roomId']}"
        pair_url = f"{root}#pair={pair['code']}"
        record_data = {
            "schemaVersion": SCHEMA, "startedAt": now(), "profile": str(profile),
            "repo": str(repo), "email": email,
            "ports": {"chat": int(config["port"]), "tls": tls_port, "host": host_port},
            "urls": {"root": root, "room": room_url},
            "room": room, "model": real.get("model"),
            "host": {"runtime": health.get("runtime"), "instanceId": health.get("instanceId")},
            "processes": processes, "logs": str(logs),
        }
        write_json(state / STATE_FILE, record_data)
        write_runner_status(profile, record_data)
        # The operator-provisioned partners are already approved and have runners; seed their
        # read-only association rows so the roster shows them as runnable. User-created partners
        # stay unlinked until the operator runs link-partner with their exact actor id.
        links = read_links(profile)
        by_actor = {row.get("actorId"): row for row in links["links"]}
        for partner in real.get("partners", []):
            if partner["partnerId"] in pending:
                continue
            row = by_actor.get(partner.get("partnerId"))
            fields = {"projectId": real.get("projectId"),
                      "runnerIndex": partner.get("index"),
                      "model": real.get("model"),
                      "grantId": grants.get(partner.get("partnerId")),
                      "configPath": partner.get("runnerConfig")}
            if row is None:
                row = {"actorId": partner.get("partnerId"),
                       "ownerAccountId": account.get("actorId"),
                       "partnerName": partner.get("partnerName"),
                       "linkedAt": now(), "source": "provisioned", **fields}
                links["links"].append(row)
                by_actor[partner.get("partnerId")] = row
            else:
                for key, value in fields.items():
                    if row.get(key) is None:
                        row[key] = value
        write_links(profile, links)
        write_json(endpoint_file, {"port": host_port})
        write_json(state / "pair.json", {"pairUrl": pair_url, "createdAt": now()})
        result = {"ok": True, "profile": str(profile), "urls": {"root": root, "room": room_url},
                  "pairUrl": pair_url, "room": room, "ports": record_data["ports"],
                  "email": email, "processes": processes, "logs": str(logs),
                  "model": real.get("model"), "hostRuntime": health.get("runtime")}
        diagnostics = [
            f"伙伴 {actor} 的原授权未恢复。请核对 restore-audit.json；需要执行时由操作员明确重新关联。"
            for actor in sorted(pending)
        ]
        detail = str((health.get("runtime") or {}).get("detail") or "")
        if (health.get("runtime") or {}).get("state") == "error":
            if "keyring" in detail.lower() or "credential" in detail.lower():
                diagnostics.append(
                    "Host 自有账号运行时需要解锁的 Secret Service（GNOME Keyring），本工具不会安装替身；"
                    "原版 Web 登录与群/伙伴界面走自建的 /selfhost-web 通道，通常仍可用。若页面被"
                    "“连接后台服务”提示挡住，请先解锁登录钥匙串后重启 start。")
            else:
                diagnostics.append("Host 自有账号运行时：" + (detail or "error") +
                                   "（不影响 /selfhost-web 群聊与任务通道）。")
        result["diagnostics"] = diagnostics
        emit(result, args.json, [
            f"原版 Web 入口已启动：{root}",
            f"项目房间：{room['name']}  {room_url}",
            f"首次配对（一次性）：{pair_url}",
            f"登录邮箱：{email}",
            "配对后在原版登录页输入邮箱，用该邮箱收到的验证码登录。",
            *diagnostics,
            f"状态：original-web.py status --profile {profile}；停止：original-web.py stop --profile {profile}",
        ])
    except BaseException as error:
        stopped = stop_pids(processes)
        try:
            (state / STATE_FILE).unlink()
        except OSError:
            pass
        for path in (state / "pair.json",):
            try:
                path.unlink()
            except OSError:
                pass
        if isinstance(error, LauncherError):
            error.diagnostics += [f"未停止的进程：{stopped}"] if stopped else []
            raise
        raise LauncherError(f"启动失败：{error}", [tail(logs / "chat.log"), tail(logs / "host.log")]) from error


def state_records(state):
    data = read_json(Path(state) / STATE_FILE)
    if not data:
        return None
    records = data.get("processes") or []
    live = [record for record in records if pid_alive(record.get("pid"), record.get("startTime"))]
    return data, records, live


def command_status(args):
    profile = Path(args.profile).resolve()
    state = profile / STATE_DIR
    loaded = state_records(state)
    if not loaded:
        result = {"ok": False, "running": False, "profile": str(profile),
                  "diagnostics": ["没有运行记录；先 original-web.py start --profile ..."]}
        emit(result, args.json, [result["diagnostics"][0]])
        return 1
    data, records, live = loaded
    ports = data.get("ports") or {}
    checks = {}
    try:
        checks["chat"] = http_json(f"http://127.0.0.1:{ports.get('chat')}/api/auth/providers")
    except Exception as error:
        checks["chat"] = {"error": type(error).__name__}
    try:
        checks["host"] = http_json(f"http://127.0.0.1:{ports.get('host')}/health")
    except Exception as error:
        checks["host"] = {"error": type(error).__name__}
    result = {"ok": bool(live) and len(live) == len(records), "running": bool(live),
              "profile": str(profile), "urls": data.get("urls"), "room": data.get("room"),
              "ports": ports, "email": data.get("email"), "model": data.get("model"),
              "processes": [{"label": record.get("label"), "pid": record.get("pid"),
                             "alive": pid_alive(record.get("pid"), record.get("startTime"))}
                            for record in records],
              "checks": checks, "logs": data.get("logs")}
    if checks.get("host", {}).get("runtime", {}).get("state") == "error":
        result["diagnostics"] = ["Host 自有账号运行时：" +
            str(checks["host"]["runtime"].get("detail") or "error") +
            "；/selfhost-web 群聊与任务通道不依赖它。"]
    human = [f"运行中：{result['running']}（{len(live)}/{len(records)} 个进程存活）",
             f"浏览器地址：{(data.get('urls') or {}).get('room')}",
             f"登录邮箱：{data.get('email')}", *result.get("diagnostics", [])]
    emit(result, args.json, human)
    return 0 if result["ok"] else 1


def command_pair(args):
    profile = Path(args.profile).resolve()
    state = profile / STATE_DIR
    loaded = state_records(state)
    if not loaded:
        raise LauncherError("没有运行中的原版 Web 入口。", ["先 original-web.py start --profile ..."])
    data, records, live = loaded
    if not live:
        raise LauncherError("原版 Web 入口没有存活进程。", ["先 original-web.py start --profile ..."])
    host = next((record for record in records if record.get("label") == "host"), None)
    token_path = Path(data["profile"]) / STATE_DIR / "host-profile" / "host-api-token"
    if not host or not token_path.is_file():
        raise LauncherError("找不到 Host 配对凭据。")
    token = token_path.read_text(encoding="utf-8").strip()
    pair = http_json(f"http://127.0.0.1:{data['ports']['host']}/web/pair", method="POST",
                     headers={"authorization": "Bearer " + token})
    pair_url = f"{data['urls']['root']}#pair={pair['code']}"
    result = {"ok": True, "pairUrl": pair_url, "root": data["urls"]["root"]}
    emit(result, args.json, [f"一次性配对链接（60 秒内使用）：{pair_url}",
                             f"配对后的常用地址：{data['urls']['room']}"])


def command_stop(args):
    profile = Path(args.profile).resolve()
    with lifecycle_lock(profile):
        return _command_stop_locked(args)


def _command_stop_locked(args):
    profile = Path(args.profile).resolve()
    state = profile / STATE_DIR
    loaded = state_records(state)
    if not loaded:
        result = {"ok": True, "stopped": [], "profile": str(profile), "diagnostics": ["没有运行记录。"]}
        emit(result, args.json, ["没有运行记录。"])
        return 0
    data, records, live = loaded
    remaining = stop_pids(records)
    if not remaining:
        for path in (state / STATE_FILE, state / "pair.json"):
            path.unlink(missing_ok=True)
    result = {"ok": not remaining, "stopped": [record.get("label") for record in records
                                              if not pid_alive(record.get("pid"), record.get("startTime"))],
              "remaining": remaining, "profile": str(profile)}
    emit(result, args.json, [f"已停止 {len(result['stopped'])} 个进程。" if result["ok"]
                             else f"仍有进程未停止：{remaining}"])
    return 0 if result["ok"] else 1


def write_private(path, text):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        stream.write(text)
    os.chmod(path, 0o600)


def _token_from_file(path):
    try:
        return Path(path).read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def _grant_for_token(db_path, project_id, actor_id, token):
    """(grantId, expires) for the exact token hash, read-only; never returns a token."""
    if not token:
        return None
    try:
        connection = sqlite3.connect(f"file:{Path(db_path)}?mode=ro", uri=True)
        try:
            return connection.execute(
                "SELECT id, expires FROM runner_grants WHERE project=? AND bot=? AND token_hash=?",
                (project_id, actor_id, hashlib.sha256(token.encode("utf-8")).hexdigest())).fetchone()
        finally:
            connection.close()
    except sqlite3.Error:
        return None


def _write_token_file(path, token):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + secrets.token_hex(4) + ".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        stream.write(token + "\n")
    os.chmod(temporary, 0o600)
    os.replace(temporary, path)


def _partner_paths(profile, index):
    root = Path(profile) / "runner" / "partners"
    directory = root / f"partner-{index}"
    return {"root": root, "dir": directory, "state": directory / "state",
            "token": root / f"partner-{index}.token",
            "config": directory / "runner.json"}


def command_link_partner(args):
    profile = Path(args.profile).resolve()
    with lifecycle_lock(profile), add_lock(profile):
        return _command_link_partner_locked(args)


def _command_link_partner_locked(args):
    """Operator authorization: bind one exact user partner to an approved runner.

    Uses the same lifecycle -> add lock order as start/stop and preview add-partner. The
    page only reads the result; it never grants permissions or sees a token.
    """
    profile, config, account, real = load_profile(args.profile)
    backend = Path(args.backend_repo).resolve() if args.backend_repo else Path(
        args.repo).resolve() if args.repo else Path(__file__).resolve().parents[2]
    chat_pkg = backend / "selfhost" / "chat"
    if not (chat_pkg / "store.py").is_file():
        raise LauncherError("找不到集成的 selfhost/chat 后端。",
                            ["用 --backend-repo 指向含 selfhost/chat/store.py 的集成检出。"])
    try:
        sys.path.insert(0, str(chat_pkg))
        from store import Store  # noqa: PLC0415
        from supervisor import Supervisor  # noqa: PLC0415
        from runner_api import RunnerAPI  # noqa: PLC0415
    except ImportError as error:
        raise LauncherError("关联伙伴需要后端 Python 环境（aiohttp 等）。",
                            [f"用配置里的 python 运行本命令：{config.get('python')} "
                             f"{Path(__file__).resolve()} link-partner ...",
                             f"导入失败：{error}"])
    actor_id = args.partner_actor.strip()
    if not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", actor_id):
        raise LauncherError("--partner-actor 必须是伙伴的完整 actor UUID；不接受仅按名字匹配。")
    python = config.get("python") or sys.executable
    database = Path(config["database"])
    store = Store(database)
    api = RunnerAPI(store)
    created_grant = None
    created_partner = False
    created_files = []
    replaced_token = None
    replaced_token_file = None
    committed = False
    partner_index = None
    try:
        supervisor = Supervisor(store)  # Its schema initialization must precede the transaction.
        store.db.execute("BEGIN IMMEDIATE")
        project = supervisor.project(real["projectId"])
        if project["owner"] != account.get("actorId"):
            raise LauncherError("预览账号不是该项目 owner，拒绝关联。")
        actor = store.actor(actor_id)
        if actor["kind"] != "bot":
            raise LauncherError("目标 actor 不是伙伴（bot）。")
        if actor["owner"] != account.get("actorId"):
            raise LauncherError("这个伙伴不属于当前预览账号，拒绝关联。",
                                ["只能关联本账号通过原版界面创建/认领的伙伴。"])
        if args.name is not None:
            if args.name.strip() != actor["name"]:
                raise LauncherError("--name 与 actor 的当前名称不一致；请只使用 --partner-actor，"
                                    "或用完全一致的名称。")
            same = [row["id"] for row in store.db.execute(
                "SELECT id FROM actors WHERE owner=? AND kind='bot' AND name=?",
                (account["actorId"], actor["name"]))]
            if len(same) != 1:
                raise LauncherError("同名伙伴不唯一，拒绝按名字关联；请使用 --partner-actor。",
                                    [f"同名 actor：{', '.join(same)}"])
        approved = store.db.execute(
            "SELECT 1 FROM control_bots WHERE project=? AND bot=?",
            (project["id"], actor_id)).fetchone()
        if not approved:
            store.db.execute("INSERT OR IGNORE INTO control_bots VALUES(?,?)",
                             (project["id"], actor_id))
        links = read_links(profile)
        link = next((row for row in links["links"] if row.get("actorId") == actor_id), None)
        existing = next((p for p in real.get("partners", []) if p.get("partnerId") == actor_id), None)
        if existing is not None:
            partner_index = int(existing["index"])
        elif link is not None and link.get("runnerIndex") is not None:
            partner_index = int(link["runnerIndex"])

        # The token on disk must identify the recorded grant. Legacy links have no ID.
        grant = None
        grant_token = None
        if existing is not None:
            token = _token_from_file(existing.get("tokenFile") or "")
            row = _grant_for_token(database, project["id"], actor_id, token)
            if row is not None and (not link or not link.get("grantId") or link["grantId"] == row[0]):
                view = api.show_grant(project["id"], row[0])
                if (view and view.get("botId") == actor_id and view.get("status") == "active"
                        and view.get("authorized")):
                    grant = view
                    grant_token = token
        if grant is None:
            active = [item for item in api.list_grants(project["id"], bot=actor_id)["items"]
                      if item.get("status") == "active" and item.get("authorized")]
            if active and not getattr(args, "reconfirm", False):
                raise LauncherError(
                    "现有配置的 runner 授权无法确认（旧格式或令牌不匹配）；不会自动多签。",
                    [f"核对后运行：original-web.py link-partner --profile {profile} "
                     f"--partner-actor {actor_id} --reconfirm；它只会撤销这个伙伴自己的旧授权并"
                     "签发一条新授权，不影响其他伙伴。"])
            for item in active:
                api.revoke(project["id"], item["grantId"])
            view, grant_token = api.grant(project["id"], actor_id, 30)
            grant = view
            created_grant = view["grantId"]
        grant_id = grant["grantId"]

        if existing is None:
            if len(real.get("partners", [])) >= 6:
                raise LauncherError("这个项目已达到 6 个真实伙伴的上限。")
            used = {int(item.get("index")) for item in real.get("partners", [])}
            candidate = partner_index if partner_index and partner_index not in used else None
            if candidate is None:
                for number in range(1, 8):
                    paths = _partner_paths(profile, number)
                    if number not in used and not paths["token"].exists() and not paths["dir"].exists():
                        candidate = number
                        break
            if candidate is None:
                raise LauncherError("找不到空闲的 runner 索引；请先清理未使用的伙伴配置。")
            partner_index = candidate
            paths = _partner_paths(profile, partner_index)
            paths["dir"].mkdir(mode=0o700, parents=True, exist_ok=True)
            paths["state"].mkdir(mode=0o700, parents=True, exist_ok=True)
            created_files.extend([paths["dir"], paths["state"]])
            if paths["token"].exists():
                raise LauncherError(f"runner 令牌文件已存在：{paths['token']}",
                                    ["不要覆盖现有伙伴；请换一个 actor 或先人工清理该索引。"])
            if not grant_token:
                raise LauncherError("无法为这个伙伴取得 runner 令牌；请用 --reconfirm 重新签发。")
            _write_token_file(paths["token"], grant_token)
            created_files.append(paths["token"])
            runner_config_path = paths["config"]
            created_files.append(runner_config_path)
            token_file = paths["token"]
            state_dir = paths["state"]
        else:
            partner_index = int(existing["index"])
            token_file = Path(existing["tokenFile"])
            state_dir = Path(existing["stateDir"])
            runner_config_path = Path(existing["runnerConfig"])
            if created_grant is not None:
                if not grant_token:
                    raise LauncherError("重新授权没有返回 runner 令牌；请重试同一命令。")
                replaced_token_file = token_file
                replaced_token = _token_from_file(token_file)
                _write_token_file(token_file, grant_token)
        runner_config = {
            "base_url": config.get("baseUrl") or f"http://127.0.0.1:{config['port']}",
            "actor_id": actor_id, "role": actor["name"], "harness": "claude",
            "binary": real.get("claude"), "model": partner_model(profile, actor_id, real.get("model")), "model_env": True,
            "instructions": (
                "Follow CURRENT_TASK exactly. Return exactly one JSON object with two fields: "
                "text (the requested answer text) and mentions (an empty array). "
                "Do not add any other field, Markdown fence, or extra text."),
            "members": {}, "project_files": False,
            "workspace_tools": bool(getattr(args, "workspace_tools", False)),
        }
        write_json(runner_config_path, runner_config)
        if existing is None:
            partner = {"index": partner_index, "partnerId": actor_id, "partnerName": actor["name"],
                       "runnerConfig": str(runner_config_path), "tokenFile": str(token_file),
                       "stateDir": str(state_dir),
                       "log": str(profile / "logs" / f"runner-{partner_index}.log"),
                       "receipt": str(profile / "logs" / f"runner-{partner_index}-receipt.jsonl")}
            real["partners"].append(partner)
            config["real"] = real
            write_json(profile / "config.json", config)
            created_partner = True
            ui_state_path = profile / "runner" / "ui-real.json"
            if ui_state_path.is_file():
                ui_state = read_json(ui_state_path, {}) or {}
                partners = [item for item in (ui_state.get("partners") or [])
                            if item.get("id") != actor_id]
                partners.append({"id": actor_id, "name": actor["name"]})
                ui_state["partners"] = partners
                write_json(ui_state_path, ui_state)
            existing = partner
        link_data = {"actorId": actor_id, "ownerAccountId": account.get("actorId"),
                     "projectId": project["id"], "partnerName": actor["name"],
                     "runnerIndex": partner_index, "model": partner_model(profile, actor_id, real.get("model")),
                     "grantId": grant_id, "grantExpiresAt": grant.get("expiresAt"),
                     "configPath": str(runner_config_path), "linkedAt": now(),
                     "source": link.get("source") if link else "operator-link"}
        if link is None:
            links["links"].append(link_data)
        else:
            link.update(link_data)
        write_links(profile, links)
        store.db.commit()
        committed = True

        runner_state = "restart-required"
        runner_pid = None
        try:
            state_data = read_json(profile / STATE_DIR / STATE_FILE)
            if state_data:
                live = state_data.get("processes") or []
                host_live = [row for row in live if row.get("label") != f"runner-{partner_index}"
                             and pid_alive(row.get("pid"), row.get("startTime"))]
                already = next((row for row in live if row.get("label") == f"runner-{partner_index}"), None)
                if already and pid_alive(already.get("pid"), already.get("startTime")):
                    if not runner_identity_ok(already.get("pid"), already.get("startTime"),
                                              str(runner_config_path)):
                        raise LauncherError(
                            "运行记录里的 runner 进程身份无法确认；不会把它当成可用，也不会覆盖它。",
                            ["先 stop（只停止能验证的进程）并核对 PID/启动时间后重试。"])
                    if already.get("grantId") == grant_id and already.get("model") == real.get("model"):
                        runner_state, runner_pid = "runnable", already["pid"]
                    # Workers load credentials and model settings once at startup.
                    elif stop_pids([already]):
                        raise LauncherError("原执行器尚未停止，不能确认它已加载新的授权或模型。")
                if host_live and runner_pid is None:
                    model, model_error = model_env()
                    if model_error:
                        runner_state = "runner-offline"
                    else:
                        runner_env = {**base_env(), **model, "PYTHONUNBUFFERED": "1",
                                      "PYTHONDONTWRITEBYTECODE": "1"}
                        child = spawn_detached([python, str(preview_agent_of(backend)),
                                                "--config", str(runner_config_path),
                                                "--token-file", str(token_file),
                                                "--state", str(state_dir),
                                                "--receipt", existing["receipt"]],
                                               cwd=backend, env=runner_env,
                                               log_path=Path(existing["log"]))
                        start_time = process_start_time(child.pid)
                        time.sleep(0.4)
                        if (child.poll() is not None or not start_time
                                or not runner_identity_ok(child.pid, start_time,
                                                          str(runner_config_path))):
                            runner_state = "runner-offline"
                        else:
                            record = {"pid": child.pid, "startTime": start_time,
                                      "label": f"runner-{partner_index}", "partnerId": actor_id,
                                      "runnerIndex": partner_index, "model": real.get("model"),
                                      "grantId": grant_id, "configPath": str(runner_config_path)}
                            state_data["processes"] = [
                                row for row in live if row.get("label") != record["label"]
                            ] + [record]
                            write_json(profile / STATE_DIR / STATE_FILE, state_data)
                            write_runner_status(profile, state_data)
                            runner_state, runner_pid = "runnable", child.pid
        except LauncherError:
            raise
        except Exception:
            runner_state = "runner-offline"
        result = {"ok": True, "partnerId": actor_id, "partnerName": actor["name"],
                  "runnerIndex": partner_index, "model": partner_model(profile, actor_id, real.get("model")), "linked": True,
                  "grantId": grant_id, "grantExpiresAt": grant.get("expiresAt"),
                  "configPath": str(runner_config_path),
                  "runnerState": runner_state, "runnerPid": runner_pid,
                  "reauthorized": created_grant is not None, "committed": True}
        human = [
            f"伙伴 {actor['name']}（{actor_id}）已关联执行配置 runner #{partner_index}"
            f"（{real.get('model')}，grant {grant_id[:8]}…）。",
            "运行器：已启动。" if runner_state == "runnable" else
            "运行器：尚未启动；用同一个已批准模型环境重新运行 original-web.py start（或再次 link-partner）后生效。",
            "现在可在原版群的邀请菜单把这个伙伴加入项目房间，然后 @ 它派单。",
        ]
        emit(result, args.json, human)
        return 0
    except BaseException as error:
        if not committed:
            store.db.rollback()
            if replaced_token_file is not None and replaced_token:
                try:
                    _write_token_file(replaced_token_file, replaced_token)
                except OSError:
                    pass
            if created_partner:
                try:
                    current = read_json(profile / "config.json", {}) or {}
                    current_real = current.get("real") or {}
                    current_real["partners"] = [item for item in current_real.get("partners", [])
                                                if item.get("partnerId") != actor_id]
                    current["real"] = current_real
                    write_json(profile / "config.json", current)
                    ui_state_path = profile / "runner" / "ui-real.json"
                    if ui_state_path.is_file():
                        ui_state = read_json(ui_state_path, {}) or {}
                        ui_state["partners"] = [item for item in (ui_state.get("partners") or [])
                                                if item.get("id") != actor_id]
                        write_json(ui_state_path, ui_state)
                except OSError:
                    pass
            for path in reversed(created_files):
                try:
                    if path.is_dir():
                        path.rmdir()
                    else:
                        path.unlink()
                except OSError:
                    pass
        suffix = "" if not committed else "；关联已提交，重试同一命令可补齐 runner"
        if created_grant is not None and not committed:
            suffix += "；本次新建的授权已撤销，不影响其他伙伴"
        if isinstance(error, LauncherError):
            error.diagnostics = list(error.diagnostics) + ([suffix] if suffix else [])
            raise
        raise LauncherError(f"关联失败{suffix}：{error}") from error
    finally:
        store.db.close()


def preview_agent_of(backend):
    return Path(backend) / "selfhost" / "runner" / "preview_agent.py"


def command_logs(args):
    state = Path(args.profile).resolve() / STATE_DIR
    loaded = state_records(state)
    logs = Path(loaded[0].get("logs")) if loaded else state / "logs"
    emit({"logs": str(logs)}, False, [str(logs)])
    return 0


def command_proxy(args):
    """Minimal loopback TLS terminator: pipe TLS bytes to the plain HTTP Chat Server."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(args.cert, args.key)
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", args.listen))
    listener.listen(64)

    def pipe(source, target):
        try:
            while True:
                chunk = source.recv(65536)
                if not chunk:
                    break
                target.sendall(chunk)
        except OSError:
            pass
        finally:
            for sock in (source, target):
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def handle(connection):
        try:
            tls = context.wrap_socket(connection, server_side=True)
        except OSError:
            connection.close()
            return
        try:
            upstream = socket.create_connection(("127.0.0.1", args.target), timeout=10)
            upstream.settimeout(None)
        except OSError:
            tls.close()
            return
        backend = threading.Thread(target=pipe, args=(upstream, tls), daemon=True)
        backend.start()
        pipe(tls, upstream)
        backend.join(timeout=2)
        for sock in (tls, upstream):
            try:
                sock.close()
            except OSError:
                pass

    while True:
        connection, _ = listener.accept()
        threading.Thread(target=handle, args=(connection,), daemon=True).start()


def emit(value, as_json, human):
    if as_json:
        print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        for line in human:
            print(line)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    start = sub.add_parser("start", help="start the original Web renderer entry point")
    start.add_argument("--profile", required=True)
    start.add_argument("--repo", default=None)
    start.add_argument("--backend-repo", default=None,
                       help="checkout with selfhost/chat/server.py and selfhost/runner/preview_agent.py "
                            "(defaults to --repo; useful when testing a split checkout)")
    start.add_argument("--room-name", default="Project room")
    start.add_argument("--local-mode", action="store_true",
                       help="start an empty account-free local profile with the original first-run guide")
    start.add_argument("--local-model-catalog", metavar="FILE",
                       help="local mode only: non-secret Host provider catalog (XDT_MODELS_PATH format)")
    start.add_argument("--link-harness", action="store_true",
                       help="link the profile's native Claude into the Host startup-check path")
    start.add_argument("--json", action="store_true")
    link = sub.add_parser("link-partner",
                          help="operator: bind a user-created partner to an approved runner")
    link.add_argument("--reconfirm", action="store_true",
                      help="migrate a turn-8 config: revoke only this partner's old grants and issue one new grant")
    link.add_argument("--profile", required=True)
    link.add_argument("--partner-actor", required=True)
    link.add_argument("--name", default=None,
                      help="optional exact name check; never used to pick an identity")
    link.add_argument("--repo", default=None)
    link.add_argument("--backend-repo", default=None)
    link.add_argument("--workspace-tools", action="store_true",
                      help="为 Claude Code 伙伴启用固定 artifact.md 本地 MCP 工具")
    link.add_argument("--json", action="store_true")
    for name, handler in (("status", command_status), ("pair", command_pair), ("stop", command_stop)):
        command = sub.add_parser(name)
        command.add_argument("--profile", required=True)
        command.add_argument("--json", action="store_true")
    logs = sub.add_parser("logs")
    logs.add_argument("--profile", required=True)
    proxy = sub.add_parser("proxy")
    proxy.add_argument("--listen", type=int, required=True)
    proxy.add_argument("--target", type=int, required=True)
    proxy.add_argument("--cert", required=True)
    proxy.add_argument("--key", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "proxy":
            command_proxy(args)
            return 0
        if args.command in ("start", "stop", "link-partner") and not Path("/proc/self/stat").is_file():
            raise LauncherError("此入口需要 Linux /proc 以核对进程归属。")
        if args.command == "start":
            if args.local_model_catalog and not args.local_mode:
                raise LauncherError("--local-model-catalog 仅适用于 --local-mode。")
            create_or_find_room.room_name = args.room_name
            return command_start(args) or 0
        return {"status": command_status, "pair": command_pair, "stop": command_stop,
                "logs": command_logs, "link-partner": command_link_partner}[args.command](args) or 0
    except LauncherError as error:
        print("original-web: " + str(error), file=sys.stderr)
        for line in error.diagnostics:
            print("  " + line, file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
