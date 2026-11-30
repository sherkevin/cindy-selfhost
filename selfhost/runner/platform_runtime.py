"""Private runner storage, executable checks and process lifetime on Windows and Linux."""
from contextlib import contextmanager
import os
from pathlib import Path
import signal
import subprocess
import uuid


def _acl_modules():
    try:
        import ntsecuritycon
        import win32api
        import win32con
        import win32security
    except ImportError as e:
        raise RuntimeError("Install pywin32 in the Windows runner Python environment") from e
    return ntsecuritycon, win32api, win32con, win32security


def _user_sid():
    _, api, con, sec = _acl_modules()
    token = sec.OpenProcessToken(api.GetCurrentProcess(), con.TOKEN_QUERY)
    return sec.GetTokenInformation(token, sec.TokenUser)[0]


def protect_new_windows_path(path):
    """Seal a newly created fixture path before any credential is placed in it."""
    rights, _, con, sec = _acl_modules()
    sid = _user_sid()
    flags = con.OBJECT_INHERIT_ACE | con.CONTAINER_INHERIT_ACE if path.is_dir() else 0
    acl = sec.ACL()
    acl.AddAccessAllowedAceEx(sec.ACL_REVISION, flags, rights.FILE_ALL_ACCESS, sid)
    sec.SetNamedSecurityInfo(str(path), sec.SE_FILE_OBJECT,
                             sec.DACL_SECURITY_INFORMATION | sec.PROTECTED_DACL_SECURITY_INFORMATION,
                             None, None, acl, None)


def verify_access(path, private):
    if os.name != "nt":
        st = path.stat()
        if st.st_uid != os.geteuid() or st.st_mode & (0o077 if private else 0o022):
            raise ValueError("Insecure local permissions")
        return
    rights, _, con, sec = _acl_modules()
    data = sec.GetNamedSecurityInfo(str(path), sec.SE_FILE_OBJECT,
                                    sec.OWNER_SECURITY_INFORMATION | sec.DACL_SECURITY_INFORMATION)
    sid = _user_sid()
    allowed = {sec.ConvertSidToStringSid(sid), "S-1-5-18", "S-1-5-32-544"}
    if sec.ConvertSidToStringSid(data.GetSecurityDescriptorOwner()) not in allowed:
        raise ValueError("Unexpected Windows owner")
    acl = data.GetSecurityDescriptorDacl()
    if not acl:
        raise ValueError("Windows path lacks an access control list")
    writes = (rights.FILE_WRITE_DATA | rights.FILE_APPEND_DATA | rights.FILE_WRITE_EA |
              rights.FILE_WRITE_ATTRIBUTES | rights.DELETE | rights.WRITE_DAC |
              rights.WRITE_OWNER | con.GENERIC_WRITE | con.GENERIC_ALL)
    for index in range(acl.GetAceCount()):
        header, mask, *fields = acl.GetAce(index)
        if header[0] == sec.ACCESS_DENIED_ACE_TYPE:
            continue
        if header[0] != sec.ACCESS_ALLOWED_ACE_TYPE:
            raise ValueError("Unsupported Windows access rule")
        if sec.ConvertSidToStringSid(fields[-1]) not in allowed and (private or mask & writes):
            raise ValueError("Windows path allows another principal excess permissions")


def private_dir(path):
    try:
        path.mkdir(mode=0o700, parents=True)
    except FileExistsError:
        pass
    else:
        if os.name == "nt":
            protect_new_windows_path(path)
    if not path.is_dir() or path.is_symlink():
        raise ValueError("Expected a private directory")
    verify_access(path, True)


@contextmanager
def state_lock(path):
    with path.open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            if lock.seek(0, 2) == 0:
                lock.write(b"0")
                lock.flush()
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def check_native(path):
    with path.open("rb") as file:
        magic = file.read(4)
        if os.name == "nt":
            if path.suffix.lower() != ".exe" or magic[:2] != b"MZ":
                raise ValueError("Provide an installed native Windows executable")
            file.seek(0x3C)
            file.seek(int.from_bytes(file.read(4), "little"))
            if file.read(4) != b"PE\0\0":
                raise ValueError("Invalid Windows executable format")
        elif magic != b"\x7fELF":
            raise ValueError("Provide an installed native Linux ELF executable")


def local_environment(env, workspace):
    if os.name != "nt":
        return
    sysroot = os.environ["SystemRoot"]
    env.update({"SystemRoot":sysroot, "WINDIR":sysroot, "SystemDrive":os.environ["SystemDrive"],
                "COMSPEC":str(Path(sysroot) / "System32/cmd.exe"), "PATH":str(Path(sysroot) / "System32"),
                "USERPROFILE":env["HOME"], "LOCALAPPDATA":env["XDG_DATA_HOME"], "APPDATA":env["XDG_CONFIG_HOME"],
                "TEMP":env["TMPDIR"], "TMP":env["TMPDIR"]})
    home = Path(env["HOME"])
    env["HOMEDRIVE"] = home.drive
    env["HOMEPATH"] = str(home)[len(home.drive):]


@contextmanager
def managed_process(cmd, **kwargs):
    job = None
    if os.name == "nt":
        import win32api
        import win32con
        import win32job
        job = win32job.CreateJobObject(None, "Local\\cindy-text-" + uuid.uuid4().hex)
        limits = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, limits)
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(cmd, **kwargs)
    try:
        if job is not None:
            handle = win32api.OpenProcess(win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE, False, proc.pid)
            try:
                win32job.AssignProcessToJobObject(job, handle)
            finally:
                handle.Close()
        yield proc
    finally:
        if job is not None:
            job.Close()
            if proc.poll() is None:
                proc.kill()
        elif proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        if proc.poll() is None:
            try:
                proc.wait(3)
            except subprocess.TimeoutExpired:
                if os.name == "nt":
                    proc.kill()
                else:
                    os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(3)
