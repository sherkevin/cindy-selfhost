#!/usr/bin/env python3
"""Verifiable local backup and restore for one stopped preview profile.

The archive contains only the profile's user-facing configuration, a
sanitized SQLite copy, smoke evidence and credential-free partner configs.
Runtime state (PIDs, sockets, locks, logs), local account/grant tokens and the
model gateway environment are never copied. Restore issues a new local account
credential and only renews still-valid, mappable manager/runner grants with
their original room/project scope and expiry; revoked, expired, unmappable or
legacy grants require explicit operator reauthorization. The archive's
manifest/counts/tar bytes all come from the same final sanitized SQLite copy.

Backup format version: 1.
"""
import argparse
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import sys
import tarfile
import tempfile
import time
import uuid

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None
try:
    import msvcrt
except ImportError:  # pragma: no cover - POSIX
    msvcrt = None

ROOT = Path(__file__).resolve().parents[2]
CHAT = ROOT / "selfhost" / "chat"
if str(CHAT) not in sys.path:
    sys.path.insert(0, str(CHAT))

from runner_api import RunnerAPI  # noqa: E402
from store import Store, digest  # noqa: E402

FORMAT_VERSION = 1
TOOL = "cindy-preview-backup"
MANIFEST = "manifest.json"
MARKER = ".restore-in-progress.json"
ARCHIVE_PREFIX = "profile/"

EXCLUDED = [
    "run.json", "ui-code", "account.json", "logs/", "lifecycle.lock",
    "runner/partners/.add.lock", "runner/hot-add.sock",
    "runner/partners/manager.token", "runner/partners/partner-N.token",
    "runner/partners/partner-N/state/", "runner/model-settings.json",
    "runner/provision.json", "original-web/state.json",
    "original-web/lifecycle.lock", "original-web/pair.json",
    "original-web/browser-port.json", "original-web/certs/",
    "original-web/endpoints/", "original-web/host-profile/",
    "original-web/host-app-data/",
]
SANITIZED = [
    "runner leases, runner operations and work claims removed",
    "active group work, discussion rounds, plans and milestone stages stopped",
    "message deferrals, device presence, recruitment slots and auth sessions removed; template host identities retained without credentials or live reports",
    "local credentials, login signing key and grant token hashes revoked",
    "legacy runner settings_file references removed; model_env=true retained",
]


class BackupError(Exception):
    pass


def _lock_supported():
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
def file_lock(path, timeout=120.0, label="备份/恢复"):
    """File mutex shared with the preview lifecycle (same lock paths)."""
    if not _lock_supported():
        raise BackupError("当前平台没有受支持的文件锁；拒绝执行备份/恢复")
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                _acquire(descriptor)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise BackupError(f"另一个{label}操作正在进行；请稍后重试")
                time.sleep(0.05)
        yield
    finally:
        try:
            _release(descriptor)
        finally:
            os.close(descriptor)


def lifecycle_lock(home):
    """Same lock file used by preview-release start/stop/add-partner."""
    return file_lock(Path(home) / "lifecycle.lock", label="预览生命周期")


def add_lock(home):
    """Same provisioning lock used by preview-release add-partner."""
    return file_lock(Path(home) / "runner" / "partners" / ".add.lock",
                     label="伙伴添加")


def original_web_lock(home):
    """Same lock used by the published original-web.py start/stop."""
    return file_lock(Path(home) / "original-web" / "lifecycle.lock",
                     label="原版网页入口")


def _pid_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _start_time(pid):
    try:
        fields = (Path("/proc") / str(int(pid)) / "stat").read_text().rsplit(") ", 1)[1].split()
        return None if fields[0] in ("Z", "X") else fields[19]
    except (OSError, TypeError, ValueError, IndexError):
        return None


def original_web_live(home):
    path = Path(home) / "original-web" / "state.json"
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [{"pid": "unknown", "corruptState": True}]
    live = []
    for record in data.get("processes") or []:
        pid, start = record.get("pid"), record.get("startTime")
        if not _pid_alive(pid):
            continue
        actual = _start_time(pid)
        if actual is None or start is None or actual == str(start):
            live.append(record)
    return live


def require_original_web_stopped(home, action):
    live = original_web_live(home)
    if live:
        pids = ", ".join(str(record.get("pid")) for record in live)
        raise BackupError(
            f"原版网页入口仍在运行或状态无法确认（pid {pids}）；{action}前请先执行 "
            f"python selfhost/deploy/original-web.py stop --profile {home}")


def _payload_entries(target):
    entries = []
    for entry in Path(target).iterdir():
        if entry.name in (MARKER, "lifecycle.lock"):
            continue
        if entry.name == "original-web" and entry.is_dir():
            # The lock we hold for this restore is not payload.
            if not [item for item in entry.iterdir() if item.name != "lifecycle.lock"]:
                continue
        entries.append(entry)
    return entries


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path):
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _read_json(path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def _write_private(path, data, mode=0o600):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if isinstance(data, str):
        data = data.encode("utf-8")
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex)
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def _table(conn, name):
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()


def _sanitize_db(conn, actions=None):
    """Remove runtime/auth/lease state from a disposable database copy."""
    actions = actions if actions is not None else []
    conn.execute("PRAGMA secure_delete=ON")
    for table in (
        "runner_leases", "runner_operations", "work_claims",
        "message_deferrals", "device_presence", "recruit_slots", "recruit_receipts",
        "login_sessions", "login_session_methods", "login_codes", "login_limits",
        "signup_tickets", "qr_handoffs",
    ):
        if _table(conn, table):
            conn.execute(f"DELETE FROM {table}")
    if _table(conn, "recruit_hosts"):
        if _table(conn, "recruit_templates"):
            conn.execute("DELETE FROM recruit_hosts WHERE id NOT IN (SELECT host FROM recruit_templates)")
            # Early backups omitted hosts even when a template still referenced one.
            for host, project in conn.execute("""
                    SELECT DISTINCT t.host,t.project FROM recruit_templates t
                    LEFT JOIN recruit_hosts h ON h.id=t.host WHERE h.id IS NULL""").fetchall():
                conn.execute("""INSERT INTO recruit_hosts(id,project,label,slots,expires)
                                VALUES(?,?,?,1,0)""",
                             (host, project, f"restored-{uuid.uuid4().hex}"))
            updates = ["secret=NULL", "expires=0"]
            for name in ("last_seen", "offers", "capabilities"):
                if _column(conn, "recruit_hosts", name):
                    updates.append(f"{name}=NULL")
            conn.execute("UPDATE recruit_hosts SET " + ",".join(updates))
        else:
            conn.execute("DELETE FROM recruit_hosts")
    if _table(conn, "group_work"):
        conn.execute("""UPDATE group_work SET status='cancelled',executor=NULL,expires=NULL
            WHERE status IN ('queued','running','stopping','needs_input')""")
    if _table(conn, "discussion_rounds"):
        conn.execute("UPDATE discussion_rounds SET state='ended' WHERE state='active'")
    if _table(conn, "group_plans"):
        conn.execute("""UPDATE group_plans SET status='stopped'
            WHERE status IN ('proposed','running','waiting')""")
    if _table(conn, "group_plan_steps"):
        conn.execute("""UPDATE group_plan_steps SET status='skipped'
            WHERE status IN ('queued','running','stopping')""")
    if _table(conn, "milestone_plans"):
        conn.execute("""UPDATE milestone_plans SET state='paused',
            reason='restored from a stopped preview backup' WHERE state='active'""")
    if _table(conn, "runner_grants"):
        conn.execute("UPDATE runner_grants SET token_hash=NULL")
    if _table(conn, "control_grants"):
        conn.execute("UPDATE control_grants SET token_hash=NULL")
    if _table(conn, "credentials"):
        conn.execute("DELETE FROM credentials")
    if _table(conn, "login_signing_key"):
        conn.execute("DELETE FROM login_signing_key")
    conn.commit()
    conn.execute("VACUUM")
    conn.commit()
    actions.extend(SANITIZED)
    return actions


def _counts(conn):
    def scalar(sql, args=()):
        try:
            row = conn.execute(sql, args).fetchone()
            return int(row[0]) if row else 0
        except sqlite3.Error:
            return 0
    return {
        "actors": scalar("SELECT count(*) FROM actors"),
        "humans": scalar("SELECT count(*) FROM actors WHERE kind='human'"),
        "companions": scalar("SELECT count(*) FROM actors WHERE kind='bot'"),
        "rooms": scalar("SELECT count(*) FROM rooms"),
        "messages": scalar("SELECT count(*) FROM messages"),
        "completedTasks": scalar("SELECT count(*) FROM group_work WHERE status='completed'"),
        "externalTasksCompleted": scalar(
            "SELECT count(*) FROM control_tasks WHERE status='completed'")
        if _table(conn, "control_tasks") else 0,
    }


def _owner(conn, config):
    project_id = (config.get("real") or {}).get("projectId")
    if project_id and _table(conn, "control_projects"):
        row = conn.execute("SELECT owner FROM control_projects WHERE id=?",
                           (project_id,)).fetchone()
        if row:
            actor = row[0]
            info = conn.execute("SELECT id,name FROM actors WHERE id=?", (actor,)).fetchone()
            email = conn.execute("SELECT email FROM login_emails WHERE actor=?",
                                 (actor,)).fetchone()
            return {"actorId": actor, "name": info[1] if info else config.get("accountName"),
                    "email": email[0] if email else None, "projectId": project_id}
    row = conn.execute("""SELECT id,name FROM actors WHERE kind='human'
        ORDER BY rowid LIMIT 1""").fetchone()
    if not row:
        raise BackupError("源 profile 中没有可恢复的本地账号")
    email = conn.execute("SELECT email FROM login_emails WHERE actor=?",
                         (row[0],)).fetchone()
    return {"actorId": row[0], "name": row[1], "email": email[0] if email else None,
            "projectId": project_id}


def _column(conn, table, name):
    try:
        return name in {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        return False


def _private_token(home, value):
    """Read a local tokenfile only when it is inside the source profile."""
    if not value:
        return None
    try:
        path = Path(value).resolve()
        path.relative_to(Path(home).resolve())
    except (OSError, ValueError):
        return None
    try:
        token = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return token or None


def _grant_metadata(conn, home, config):
    """Describe only still-valid grants mappable to a local tokenfile.

    The metadata contains grant ids, scope and expiry (not tokens or token
    hashes). Restore uses it to recreate the *same* scope and remaining expiry
    instead of minting fresh project-wide grants.
    """
    real = config.get("real") or {}
    project = real.get("projectId")
    now = int(time.time())
    result = {"manager": {"status": "no-project"}, "runners": []}
    if not project or not _table(conn, "control_grants"):
        return result
    manager_path = real.get("managerTokenFile") or (
        Path(home) / "runner" / "partners" / "manager.token")
    manager_token = _private_token(home, manager_path)
    manager = {"status": "missing"}
    if manager_token:
        row = conn.execute(
            "SELECT id,project,name,role,expires FROM control_grants WHERE token_hash=?",
            (digest(manager_token),)).fetchone()
        if row and row[1] == project and row[3] in ("manager", "reader", "reviewer"):
            manager = {"status": "valid" if row[4] > now else "expired",
                       "grantId": row[0], "role": row[3], "name": row[2],
                       "scope": "project", "expires": int(row[4])}
        elif row:
            manager = {"status": "expired" if row[4] <= now else "unmapped",
                       "grantId": row[0], "role": row[3], "name": row[2],
                       "scope": "project", "expires": int(row[4])}
        else:
            manager = {"status": "unmapped"}
    result["manager"] = manager
    web_links = _read_json(Path(home) / "original-web" / "partner-links.json", {})
    links = web_links.get("links", []) if isinstance(web_links, dict) else []
    has_room = _column(conn, "runner_grants", "room")
    for partner in real.get("partners", []):
        index = partner.get("index")
        entry = {"index": index, "partnerId": partner.get("partnerId"),
                 "status": "missing", "scope": "none", "room": None, "expires": None}
        path = partner.get("tokenFile") or (
            Path(home) / "runner" / "partners" / f"partner-{index}.token")
        token = _private_token(home, path)
        hint = partner.get("runnerGrantId")
        row = None
        if token and _table(conn, "runner_grants"):
            columns = "id,project,bot,expires,room" if has_room else "id,project,bot,expires,NULL"
            row = conn.execute(
                f"SELECT {columns} FROM runner_grants WHERE token_hash=?",
                (digest(token),)).fetchone()
        if row and row[1] == project and row[2] == partner.get("partnerId"):
            entry.update(grantId=row[0], expires=int(row[3]),
                         room=row[4] if has_room else None)
            entry["scope"] = "room" if entry["room"] else "project"
            entry["status"] = "valid" if row[3] > now else "expired"
        elif row:
            entry["status"] = "unmapped"
        elif hint and _table(conn, "runner_grants"):
            columns = ("id,project,bot,token_hash,expires,room" if has_room
                       else "id,project,bot,token_hash,expires,NULL")
            stale = conn.execute(
                f"SELECT {columns} FROM runner_grants WHERE id=?", (hint,)).fetchone()
            if stale:
                entry.update(grantId=stale[0], expires=int(stale[4]),
                             room=stale[5] if has_room else None)
                entry["scope"] = "room" if entry["room"] else "project"
                if stale[3] is None:
                    entry["status"] = "revoked"
                elif stale[4] <= now:
                    entry["status"] = "expired"
                else:
                    entry["status"] = "unmapped"
        if entry["status"] == "valid":
            slot = None
            if _table(conn, "recruit_slots"):
                slot = conn.execute("SELECT room,expires FROM recruit_slots WHERE grant_id=? LIMIT 1",
                                    (entry["grantId"],)).fetchone()
            if slot:
                entry.update(origin="recruitment", status="requires-recruitment", scope="room",
                             room=slot[0], expires=min(slot[1], entry["expires"]))
            else:
                entry["origin"] = "profile"
                for link in links:
                    if (isinstance(link, dict) and link.get("projectId") == project
                            and link.get("actorId") == entry["partnerId"]
                            and link.get("runnerIndex") == index and link.get("grantId") == row[0]
                            and link.get("source") in ("operator-link", "provisioned")):
                        entry["webAssociation"] = {"source": link["source"], "owner": link.get("ownerAccountId")}
                        break
        result["runners"].append(entry)
    result["checkedAt"] = _now()
    return result


def _sanitize_runner_config(value):
    changed = False
    if "settings_file" in value:
        value.pop("settings_file")
        value["model_env"] = True
        changed = True
    return changed


def _archive_name(relative):
    return ARCHIVE_PREFIX + relative.replace("\\", "/")


def _add_bytes(tar, name, data, mode=0o600):
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mode = mode
    info.mtime = 0
    info.uid = 0
    info.gid = 0
    info.uname = ""
    info.gname = ""
    tar.addfile(info, io.BytesIO(data))


def _archive_config(config):
    """Strip source-profile paths; restore recomputes them for the target."""
    value = json.loads(json.dumps(config))
    for key in ("profile", "database", "log"):
        value.pop(key, None)
    real = value.get("real")
    if isinstance(real, dict):
        for key in ("managerTokenFile", "settingsFile"):
            real.pop(key, None)
        for partner in real.get("partners", []):
            for key in ("runnerConfig", "tokenFile", "stateDir", "log", "receipt"):
                partner.pop(key, None)
    return value


def _archive_ui_state(state):
    value = json.loads(json.dumps(state))
    value.pop("managerTokenFile", None)
    value.pop("settingsFile", None)
    return value


def _profile_bytes(home, config):
    """Return {relative_path: bytes} for the allowlisted, secret-free subset."""
    files = {}
    files["config.json"] = json.dumps(_archive_config(config), ensure_ascii=False,
                                      indent=2, sort_keys=True).encode("utf-8") + b"\n"
    smoke = _read_json(home / "smoke.json")
    if smoke is not None:
        files["smoke.json"] = json.dumps(smoke, ensure_ascii=False,
                                         indent=2, sort_keys=True).encode("utf-8") + b"\n"
    ui_state = _read_json(home / "runner" / "ui-real.json")
    if ui_state is not None:
        files["runner/ui-real.json"] = json.dumps(
            _archive_ui_state(ui_state), ensure_ascii=False,
            indent=2, sort_keys=True).encode("utf-8") + b"\n"
    real = config.get("real") or {}
    for partner in real.get("partners", []):
        index = partner.get("index")
        path = partner.get("runnerConfig") or str(
            home / "runner" / "partners" / f"partner-{index}" / "runner.json")
        candidate = Path(path)
        if not candidate.is_file() or not candidate.resolve().is_relative_to(home):
            continue
        value = _read_json(candidate)
        if not isinstance(value, dict):
            continue
        _sanitize_runner_config(value)
        relative = candidate.resolve().relative_to(home).as_posix()
        files[relative] = json.dumps(value, ensure_ascii=False, indent=2,
                                     sort_keys=True).encode("utf-8") + b"\n"
    return files


def _copy_database(source, destination):
    source_conn = sqlite3.connect(str(source))
    destination_conn = sqlite3.connect(str(destination))
    try:
        source_conn.execute("PRAGMA query_only=ON")
        source_conn.backup(destination_conn)
    finally:
        destination_conn.close()
        source_conn.close()


def _source_paths(home, config):
    paths = [Path(home) / "config.json", Path(home) / "data" / "preview.sqlite"]
    real = config.get("real") or {}
    for partner in real.get("partners", []):
        index = partner.get("index")
        candidate = Path(partner.get("runnerConfig") or
                         Path(home) / "runner" / "partners" / f"partner-{index}" / "runner.json")
        if candidate.is_file():
            paths.append(candidate)
    return paths


def _fingerprint(paths):
    return {str(Path(path).resolve()): _sha256_file(Path(path)) for path in paths}


def create_backup(home, output):
    home = Path(home).resolve()
    output = Path(output).resolve()
    if not (home / "config.json").is_file() or not (home / "data" / "preview.sqlite").is_file():
        raise BackupError("不是可备份的预览 profile：缺少 config.json 或 data/preview.sqlite")
    try:
        output.relative_to(home)
    except ValueError:
        pass
    else:
        raise BackupError("备份归档不能写进源 profile 目录")
    if output.exists():
        raise BackupError(f"备份归档已存在：{output}")
    output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix="cindy-preview-backup-"))
    os.chmod(temporary, 0o700)
    try:
        # The same lifecycle/add/original-web mutexes used by both published
        # entries cover the source check, config/partner read and SQLite snapshot.
        with lifecycle_lock(home), add_lock(home), original_web_lock(home):
            require_original_web_stopped(home, "备份")
            if (home / "run.json").exists():
                raise BackupError("预览仍在运行或运行记录未清理；请先执行 stop")
            if (home / MARKER).exists():
                raise BackupError("该 profile 有一次未完成的恢复；请先完成 restore")
            config = _read_json(home / "config.json")
            if not isinstance(config, dict):
                raise BackupError("config.json 不是有效 JSON")
            sources = _source_paths(home, config)
            before = _fingerprint(sources)
            database = temporary / "preview.sqlite"
            _copy_database(home / "data" / "preview.sqlite", database)
            conn = sqlite3.connect(str(database))
            try:
                # Read grant validity from the pre-sanitize copy while token
                # hashes still exist; the archive itself will not contain them.
                grants = _grant_metadata(conn, home, config)
                sanitized = _sanitize_db(conn)
                counts = _counts(conn)
                owner = _owner(conn, config)
            finally:
                conn.close()
            # Read the snapshot only after sanitize/secure_delete/VACUUM so the
            # manifest, counts and archive entity all describe the final bytes.
            files = {"data/preview.sqlite": database.read_bytes()}
            files.update(_profile_bytes(home, config))
            after = _fingerprint(sources)
            if before != after or (home / "run.json").exists() or (home / MARKER).exists():
                raise BackupError("源 profile 在备份期间发生变化；请 stop 后重试")
            records = []
            for relative, data in sorted(files.items()):
                records.append({"path": relative, "size": len(data),
                                "sha256": _sha256(data), "mode": "0600"})
            real = config.get("real") or {}
            manifest = {
                "formatVersion": FORMAT_VERSION,
                "tool": TOOL,
                "createdAt": _now(),
                "sourceStopped": True,
                "account": {"actorId": owner["actorId"], "name": owner["name"],
                            "email": owner["email"], "kind": "local"},
                "project": {"projectId": real.get("projectId"),
                            "projectName": real.get("projectName"),
                            "model": real.get("model"),
                            "modelEnv": real.get("modelEnv")},
                "partners": [{"index": partner.get("index"),
                              "partnerId": partner.get("partnerId"),
                              "partnerName": partner.get("partnerName")}
                             for partner in real.get("partners", [])],
                "counts": counts,
                "grants": grants,
                "files": records,
                "excluded": EXCLUDED,
                "sanitized": sanitized,
                "versionNotes": (
                    "Backup format 1. Runtime PIDs/sockets/locks/logs, account and grant "
                    "tokens, model gateway secrets and active leases are not included. "
                    "Grant metadata records only the original scope/expiry of still-valid "
                    "local authorization; revoked/expired grants are not reissued."),
            }
        manifest_bytes = json.dumps(manifest, ensure_ascii=False,
                                    indent=2, sort_keys=True).encode("utf-8") + b"\n"
        descriptor = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                with tarfile.open(fileobj=stream, mode="w:gz") as tar:
                    _add_bytes(tar, MANIFEST, manifest_bytes)
                    for record in records:
                        data = files[record["path"]]
                        _add_bytes(tar, _archive_name(record["path"]), data, 0o600)
            os.chmod(output, 0o600)
        except BaseException:
            output.unlink(missing_ok=True)
            raise
        archive_sha = _sha256_file(output)
        return {"ok": True, "archive": str(output), "archiveSha256": archive_sha,
                "formatVersion": FORMAT_VERSION, "counts": counts,
                "files": [record["path"] for record in records],
                "excluded": EXCLUDED, "sanitized": sanitized,
                "account": owner}
    finally:
        shutil.rmtree(temporary, ignore_errors=True)


def _safe_member(name):
    normalized = name.replace("\\", "/")
    if (not normalized.startswith(ARCHIVE_PREFIX)
            or normalized.startswith("/")
            or "\x00" in normalized
            or ".." in normalized.split("/")):
        raise BackupError(f"归档包含不安全的路径：{name}")
    return normalized[len(ARCHIVE_PREFIX):]


def verify_archive(archive):
    archive = Path(archive).resolve()
    if not archive.is_file():
        raise BackupError(f"找不到备份归档：{archive}")
    try:
        with tarfile.open(archive, mode="r:gz") as tar:
            members = tar.getmembers()
            names = [member.name for member in members]
            if len(names) != len(set(names)):
                raise BackupError("归档包含重复成员")
            if MANIFEST not in names or names.count(MANIFEST) != 1:
                raise BackupError("归档缺少唯一 manifest.json")
            manifest_file = tar.extractfile(MANIFEST)
            if manifest_file is None:
                raise BackupError("归档 manifest 不可读")
            manifest = json.loads(manifest_file.read().decode("utf-8"))
            if manifest.get("formatVersion") != FORMAT_VERSION:
                raise BackupError("不支持的备份格式版本")
            records = manifest.get("files")
            if not isinstance(records, list):
                raise BackupError("归档 manifest 缺少 files")
            expected = {MANIFEST}
            for record in records:
                path = record.get("path")
                if not isinstance(path, str):
                    raise BackupError("归档 manifest 路径无效")
                member_name = _archive_name(path)
                _safe_member(member_name)
                expected.add(member_name)
                member = tar.getmember(member_name)
                if not member.isfile():
                    raise BackupError(f"归档成员不是普通文件：{member_name}")
                stream = tar.extractfile(member)
                if stream is None:
                    raise BackupError(f"归档成员不可读：{member_name}")
                hasher = hashlib.sha256()
                size = 0
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    hasher.update(chunk)
                    size += len(chunk)
                if size != record.get("size") or hasher.hexdigest() != record.get("sha256"):
                    raise BackupError(f"归档成员校验失败：{path}")
            actual = {name for name in names if name != MANIFEST}
            if actual != (expected - {MANIFEST}):
                raise BackupError("归档包含 manifest 未列出的成员")
    except (tarfile.TarError, OSError, EOFError, ValueError, KeyError) as error:
        if isinstance(error, BackupError):
            raise
        raise BackupError(f"损坏或不可读的备份归档：{type(error).__name__}") from error
    return manifest, _sha256_file(archive)


def _retarget_config(config, target):
    target = Path(target)
    config["profile"] = str(target)
    config["database"] = str(target / "data" / "preview.sqlite")
    config["log"] = str(target / "logs" / "server.log")
    real = config.get("real")
    if isinstance(real, dict):
        real["managerTokenFile"] = str(target / "runner" / "partners" / "manager.token")
        real["settingsFile"] = str(target / "runner" / "model-settings.json")
        for partner in real.get("partners", []):
            index = partner.get("index")
            partner["runnerConfig"] = str(
                target / "runner" / "partners" / f"partner-{index}" / "runner.json")
            partner["tokenFile"] = str(
                target / "runner" / "partners" / f"partner-{index}.token")
            partner["stateDir"] = str(
                target / "runner" / "partners" / f"partner-{index}" / "state")
            partner["log"] = str(target / "logs" / f"runner-{index}.log")
            partner["receipt"] = str(target / "logs" / f"runner-{index}-receipt.jsonl")
    return config


def _retarget_ui_state(state, target):
    if not isinstance(state, dict):
        return state
    real = state.get("real")
    target = Path(target)
    if isinstance(real, dict) and state.get("mode") == "real":
        state["managerTokenFile"] = str(target / "runner" / "partners" / "manager.token")
        state["settingsFile"] = str(target / "runner" / "model-settings.json")
    state["managerTokenFile"] = str(target / "runner" / "partners" / "manager.token")
    return state


def _clear_target(target, marker):
    for child in target.iterdir():
        if child in (marker, Path(target) / "lifecycle.lock"):
            continue
        if child.is_dir() and not child.is_symlink():
            if child.name == "original-web":
                # Preserve the original-web lock we hold while clearing the rest.
                for item in child.iterdir():
                    if item.name == "lifecycle.lock":
                        continue
                    if item.is_dir() and not item.is_symlink():
                        shutil.rmtree(item)
                    else:
                        item.unlink()
                continue
            shutil.rmtree(child)
        else:
            child.unlink()


def _extract_archive(archive, target, manifest):
    with tarfile.open(archive, mode="r:gz") as tar:
        for record in manifest["files"]:
            relative = record["path"]
            member_name = _archive_name(relative)
            member = tar.getmember(member_name)
            if not member.isfile():
                raise BackupError(f"归档成员不是普通文件：{member_name}")
            relative = _safe_member(member_name)
            destination = (target / relative).resolve()
            if not destination.is_relative_to(target.resolve()):
                raise BackupError(f"归档路径越界：{relative}")
            destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            stream = tar.extractfile(member)
            data = stream.read() if stream else b""
            if len(data) != record.get("size") or _sha256(data) != record.get("sha256"):
                raise BackupError(f"提取后校验失败：{relative}")
            _write_private(destination, data)


def restore_backup(archive, target):
    manifest, archive_sha = verify_archive(archive)
    target = Path(target).resolve()
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if target.exists():
        if not target.is_dir():
            raise BackupError("恢复目标不是目录")
        if not (target / MARKER).exists() and _payload_entries(target):
            raise BackupError("恢复目标已存在且不是本工具的中断恢复；请换一个空目录")
    else:
        target.mkdir(mode=0o700)
    # The same lifecycle/original-web mutexes used by both entry points serialize
    # this destination. A second restore waits; after the first finishes it sees
    # the completed target rather than treating an active writer as an interruption.
    with lifecycle_lock(target), original_web_lock(target):
        require_original_web_stopped(target, "恢复")
        marker = target / MARKER
        if marker.exists():
            try:
                state = json.loads(marker.read_text(encoding="utf-8"))
            except ValueError as error:
                raise BackupError("恢复标记损坏") from error
            if state.get("archiveSha256") != archive_sha:
                raise BackupError("目标目录属于另一份备份的未完成恢复")
        elif _payload_entries(target):
            raise BackupError("恢复目标已存在且不是本工具的中断恢复；请换一个空目录")
        return _restore_into(target, Path(archive).resolve(), manifest, archive_sha)


def _issue_preserved_grants(store, target, config, metadata):
    """Recreate only grants that were valid and mappable in the source.

    Returns non-sensitive audit data. A missing/legacy grant record never
    triggers a default grant, so revocation/expiry/room scope cannot silently
    become a fresh 30-day project-wide authorization.
    """
    conn = store.db
    real = config.get("real") or {}
    project = real.get("projectId")
    now = int(time.time())
    reissued = {"accountCredential": True, "managerGrant": False,
                "runnerGrants": 0, "modelSettings": "credential-free",
                "legacyGrantMetadata": metadata is None,
                "reauthorizationRequired": False, "details": []}
    if not project:
        return reissued
    if not isinstance(metadata, dict):
        reissued["reauthorizationRequired"] = True
        reissued["details"].append({
            "kind": "manager", "status": "no-grant-metadata",
            "message": "归档没有可验证的授权元数据；请操作员明确重新授权"})
        return reissued
    manager = metadata.get("manager") or {}
    manager_row = None
    if manager.get("status") == "valid" and _table(conn, "control_grants"):
        manager_row = conn.execute(
            "SELECT name,role,expires FROM control_grants WHERE id=? AND project=? "
            "AND role IN ('manager','reader','reviewer') AND role=? AND expires=? AND expires>?",
            (manager.get("grantId"), project, manager.get("role"), manager.get("expires"), now),
        ).fetchone()
    if manager_row:
        grant_id, token = str(uuid.uuid4()), "scp_" + secrets.token_urlsafe(48)
        conn.execute(
            "INSERT INTO control_grants(id,project,name,role,token_hash,expires) "
            "VALUES(?,?,?,?,?,?)",
            (grant_id, project, manager_row["name"], manager_row["role"], digest(token),
             manager_row["expires"]))
        _write_private(target / "runner" / "partners" / "manager.token", token + "\n")
        reissued["managerGrant"] = True
        reissued["details"].append({
            "kind": "manager", "status": "reissued", "sourceGrantId": manager.get("grantId"),
            "newGrantId": grant_id, "role": manager_row["role"],
            "scope": "project", "expires": int(manager["expires"])})
    else:
        reissued["reauthorizationRequired"] = True
        reissued["details"].append({
            "kind": "manager", "status": ("unmapped" if manager.get("status") == "valid" else manager.get("status", "missing")),
            "message": "原 manager 授权不是仍有效且可映射的配置授权；"
                       "未新签项目权限，请操作员明确重新授权"})
    api = RunnerAPI(store)
    web_links = []
    entries = metadata.get("runners") or []
    for partner in real.get("partners", []):
        matching = [entry for entry in entries if entry.get("index") == partner["index"]
                    and entry.get("partnerId") == partner["partnerId"]]
        entry = matching[0] if len(matching) == 1 else {}
        status = entry.get("status", "unmapped")
        if status == "valid" and entry.get("origin") != "profile":
            status = "unverified-origin"
        expires = entry.get("expires")
        room = entry.get("room")
        if status == "valid":
            row = conn.execute(
                "SELECT 1 FROM runner_grants g JOIN control_bots c ON c.project=g.project AND c.bot=g.bot "
                "WHERE g.id=? AND g.project=? AND g.bot=? AND g.room IS ? AND g.expires=? AND g.expires>?",
                (entry.get("grantId"), project, partner["partnerId"], room, expires, now),
            ).fetchone()
            if not row or entry.get("scope") != ("room" if room else "project"):
                status = "unmapped"
            elif room and not api._room_authorized(project, room, partner["partnerId"]):
                status = "room-not-authorized"
        if status == "valid":
            grant_id, token = str(uuid.uuid4()), "rnr_" + secrets.token_urlsafe(48)
            conn.execute(
                "INSERT INTO runner_grants(id,project,bot,token_hash,expires,room) VALUES(?,?,?,?,?,?)",
                (grant_id, project, partner["partnerId"], digest(token), expires, room))
            token_path = Path(partner["tokenFile"])
            _write_private(token_path, token + "\n")
            partner["runnerGrantId"] = grant_id
            partner["grantExpires"] = expires
            partner["grantRoom"] = room
            link = entry.get("webAssociation")
            if isinstance(link, dict) and link.get("source") in ("operator-link", "provisioned"):
                owned = conn.execute(
                    "SELECT p.owner FROM control_projects p JOIN actors a ON a.owner=p.owner "
                    "WHERE p.id=? AND a.id=? AND a.kind='bot' AND p.owner=?",
                    (project, partner["partnerId"], link.get("owner")),
                ).fetchone()
                if owned:
                    web_links.append({"actorId": partner["partnerId"], "ownerAccountId": owned[0],
                                      "projectId": project, "partnerName": partner["partnerName"],
                                      "runnerIndex": partner["index"], "model": real.get("model"),
                                      "grantId": grant_id, "grantExpiresAt": expires,
                                      "configPath": partner["runnerConfig"], "linkedAt": _now(),
                                      "source": link["source"]})
            reissued["runnerGrants"] += 1
            reissued["details"].append({
                "kind": "runner", "index": entry.get("index"),
                "partnerId": partner["partnerId"], "status": "reissued",
                "sourceGrantId": entry.get("grantId"), "newGrantId": grant_id,
                "scope": "room" if room else "project", "room": room,
                "expires": expires})
        else:
            reissued["reauthorizationRequired"] = True
            reissued["details"].append({
                "kind": "runner", "index": entry.get("index"),
                "partnerId": partner.get("partnerId"), "status": status or "missing",
                "scope": entry.get("scope"), "room": entry.get("room"),
                "expires": expires,
                "message": "原 runner 授权不是仍有效且可映射的配置授权；"
                           "未新签项目权限，请操作员明确重新授权"})
    if web_links:
        _write_private(target / "original-web" / "partner-links.json",
                       json.dumps({"schemaVersion": 1, "links": web_links}, ensure_ascii=False) + "\n")
    if not (metadata.get("runners") or []):
        reissued["reauthorizationRequired"] = True
    return reissued


def _ensure_runtime_dirs(target, config):
    """Create empty private runtime dirs needed by either published entry."""
    target = Path(target)
    real = config.get("real") or {}
    paths = [target / "logs", target / "original-web" / "logs",
             target / "original-web" / "endpoints",
             target / "original-web" / "host-profile"]
    for partner in real.get("partners", []):
        if partner.get("stateDir"):
            paths.append(Path(partner["stateDir"]))
    for directory in paths:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(directory, 0o700)


def _restore_into(target, archive, manifest, archive_sha):
    marker = target / MARKER
    _write_private(marker, json.dumps({
        "formatVersion": FORMAT_VERSION,
        "tool": TOOL,
        "archiveSha256": archive_sha,
        "pid": os.getpid(),
        "startedAt": _now(),
    }, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    _clear_target(target, marker)
    try:
        _extract_archive(Path(archive).resolve(), target, manifest)
        config_path = target / "config.json"
        config = _read_json(config_path)
        if not isinstance(config, dict):
            raise BackupError("恢复的 config.json 无效")
        config = _retarget_config(config, target)
        # Keep the target unstartable by the published original-web entry until
        # the restore has fully succeeded: it does not inspect our marker.
        config_path.unlink()
        ui_path = target / "runner" / "ui-real.json"
        if ui_path.exists():
            ui = _retarget_ui_state(_read_json(ui_path), target)
            _write_private(ui_path, json.dumps(ui, ensure_ascii=False,
                                               indent=2, sort_keys=True) + "\n")
        real = config.get("real") or {}
        for partner in real.get("partners", []):
            runner_path = Path(partner["runnerConfig"])
            if runner_path.exists():
                value = _read_json(runner_path)
                if isinstance(value, dict):
                    _sanitize_runner_config(value)
                    _write_private(runner_path, json.dumps(value, ensure_ascii=False,
                                                           indent=2, sort_keys=True) + "\n")
        database = target / "data" / "preview.sqlite"
        if not database.is_file():
            raise BackupError("恢复归档缺少 data/preview.sqlite")
        store = Store(database)
        try:
            _sanitize_db(store.db)
            owner = _owner(store.db, config)
            store.db.execute("DELETE FROM credentials")
            token = secrets.token_urlsafe(32)
            store.db.execute("INSERT INTO credentials VALUES(?,?)",
                             (digest(token), owner["actorId"]))
            account = {"schemaVersion": 1, "kind": "bootstrap",
                       "actorId": owner["actorId"], "name": owner["name"],
                       "email": owner["email"], "token": token,
                       "createdAt": _now()}
            _write_private(target / "account.json",
                           json.dumps(account, ensure_ascii=False,
                                      indent=2, sort_keys=True) + "\n")
            reissued = _issue_preserved_grants(
                store, target, config, manifest.get("grants"))
            if real.get("projectId"):
                _write_private(target / "runner" / "model-settings.json",
                               json.dumps({"schemaVersion": 1,
                                           "model": real.get("model"),
                                           "model_env": "inherit", "env": {}},
                                          ensure_ascii=False, indent=2,
                                          sort_keys=True) + "\n")
            counts = _counts(store.db)
        finally:
            store.db.close()
        audit = {
            "formatVersion": FORMAT_VERSION,
            "tool": TOOL,
            "archiveSha256": archive_sha,
            "restoredAt": _now(),
            "source": manifest.get("sourceStopped") and "stopped profile" or "profile",
            "account": {"actorId": owner["actorId"], "name": owner["name"],
                        "email": owner["email"]},
            "project": manifest.get("project"),
            "partners": manifest.get("partners"),
            "counts": counts,
            "grantMetadata": manifest.get("grants"),
            "excluded": manifest.get("excluded"),
            "sanitized": manifest.get("sanitized"),
            "reissued": reissued,
            "versionNotes": (
                "Restore format 1. Local account credential is new. Only grants that "
                "were still valid and mappable in the source are reissued, preserving "
                "their room/project scope and exact remaining expiry; revoked, expired "
                "or ambiguous grants stay invalid and require explicit reauthorization. "
                "Model gateway environment is inherited at start and was never backed up."),
        }
        _ensure_runtime_dirs(target, config)
        _write_private(target / "backup-manifest.json",
                       json.dumps(manifest, ensure_ascii=False,
                                  indent=2, sort_keys=True) + "\n")
        _write_private(target / "restore-audit.json",
                       json.dumps(audit, ensure_ascii=False,
                                  indent=2, sort_keys=True) + "\n")
        # config.json is deliberately last: original-web does not understand the
        # restore marker, so a killed/partial restore must not look startable.
        _write_private(config_path, json.dumps(config, ensure_ascii=False,
                                               indent=2, sort_keys=True) + "\n")
        marker.unlink(missing_ok=True)
        for directory in (target, target / "data", target / "logs", target / "runner",
                          target / "runner" / "partners"):
            if directory.exists():
                os.chmod(directory, 0o700)
        return {"ok": True, "target": str(target), "archiveSha256": archive_sha,
                "counts": counts, "reissued": reissued, "audit": audit}
    except BaseException:
        # Marker stays: rerunning restore of the same archive resumes safely.
        raise


def summary(manifest):
    return {
        "formatVersion": manifest.get("formatVersion"),
        "tool": manifest.get("tool"),
        "createdAt": manifest.get("createdAt"),
        "project": manifest.get("project"),
        "account": manifest.get("account"),
        "partners": manifest.get("partners"),
        "counts": manifest.get("counts"),
        "grants": manifest.get("grants"),
        "files": [record.get("path") for record in manifest.get("files", [])],
        "excluded": manifest.get("excluded"),
        "sanitized": manifest.get("sanitized"),
    }
