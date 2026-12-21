"""Windows x64 AppContainer launcher. Never fall back to unrestricted execution."""
import ctypes as c
from ctypes import wintypes as w
import os
import msvcrt
import sys
from pathlib import Path
import time
from _sha2 import sha256

from .local_paths import local_path
from .runtime_manifest import FILES, SDK_HASHES

P = c.c_void_p
DWORD = w.DWORD
K = c.WinDLL("kernel32", use_last_error=True)
U = c.WinDLL("userenv")
A = c.WinDLL("advapi32")
OLE = c.WinDLL("ole32")


class Startup(c.Structure):
    _fields_ = [("cb", DWORD), ("reserved", P), ("desktop", P), ("title", P),
                ("coords", DWORD * 8), ("show", w.WORD), ("size", w.WORD),
                ("reserved2", P), ("stdin", P), ("stdout", P), ("stderr", P), ("attrs", P)]


class Process(c.Structure):
    _fields_ = [("process", P), ("thread", P), ("pid", DWORD), ("tid", DWORD)]


class Caps(c.Structure):
    _fields_ = [("sid", P), ("capabilities", P), ("count", DWORD), ("reserved", DWORD)]


def api(dll, name, result, *args):
    fn = getattr(dll, name)
    fn.argtypes, fn.restype = args, result
    return fn


S = c.c_wchar_p
create_profile = api(U, "CreateAppContainerProfile", c.c_long, S, S, S, P, DWORD, P)
delete_profile = api(U, "DeleteAppContainerProfile", c.c_long, S)
sid_string = api(A, "ConvertSidToStringSidW", w.BOOL, P, P)
get_folder = api(U, "GetAppContainerFolderPath", c.c_long, S, P)
init_attrs = api(K, "InitializeProcThreadAttributeList", w.BOOL, P, DWORD, DWORD, P)
set_attr = api(K, "UpdateProcThreadAttribute", w.BOOL, P, DWORD, c.c_size_t, P, c.c_size_t, P, P)
spawn = api(K, "CreateProcessW", w.BOOL, S, S, P, P, w.BOOL, DWORD, P, S, P, P)
wait = api(K, "WaitForSingleObject", DWORD, P, DWORD)
kill = api(K, "TerminateProcess", w.BOOL, P, DWORD)
close = api(K, "CloseHandle", w.BOOL, P)
exit_code = api(K, "GetExitCodeProcess", w.BOOL, P, P)
job_create = api(K, "CreateJobObjectW", P, P, S)
job_limit = api(K, "SetInformationJobObject", w.BOOL, P, DWORD, P, DWORD)


def folder_for(sid):
    name, path = S(), S()
    try:
        if not sid_string(sid, c.byref(name)) or get_folder(name, c.byref(path)) != 0:
            raise OSError
        return local_path(path.value)
    finally:
        if name:
            K.LocalFree(c.cast(name, P))
        if path:
            OLE.CoTaskMemFree(c.cast(path, P))


peek = api(K, "PeekNamedPipe", w.BOOL, P, P, DWORD, P, P, P)


def cancelled():
    # The controller holds the write end open until cancellation or process exit.
    return not peek(msvcrt.get_osfhandle(sys.stdin.fileno()), None, 0, None, None, None)


def launch(folder, sid):
    if cancelled():
        return "stopped"
    # Bind the probe to a kill-on-close job at process creation, including on UI cancellation.
    job = P(job_create(None, None))
    if not job:
        return "box_job"
    attrs = None
    proc = Process()
    try:
        limits = (DWORD * 36)()  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION x64
        limits[4] = 0x2000
        if not job_limit(job, 9, limits, c.sizeof(limits)):
            return "box_job"
        size = c.c_size_t()
        init_attrs(None, 2, 0, c.byref(size))
        raw = c.create_string_buffer(size.value)
        if not init_attrs(raw, 2, 0, c.byref(size)):
            return "box_attrs"
        attrs = c.cast(raw, P)
        caps = Caps(sid, None, 0, 0)
        for attr, obj in ((0x20009, caps), (0x2000D, job)):
            if not set_attr(attrs, 0, attr, c.byref(obj), c.sizeof(obj), None, None):
                return "box_attrs"
        startup = Startup(cb=c.sizeof(Startup), attrs=attrs)
        exe = str(folder / "python.exe")
        args = c.create_unicode_buffer('"python.exe" -I -B -S native_child.py')
        windows = os.environ["SystemRoot"]
        env = c.create_unicode_buffer("\0".join((
            "LOCALAPPDATA=" + str(folder), "PATH=" + windows + "\\System32",
            "SystemRoot=" + windows, "TEMP=" + str(folder), "TMP=" + str(folder),
            "WINDIR=" + windows)) + "\0")
        if not spawn(exe, args, None, None, False, 0x08080400, env, str(folder),
                     c.byref(startup), c.byref(proc)):
            return {5: "box_denied", 1260: "box_denied"}.get(c.get_last_error(), "box_spawn")
        deadline = time.monotonic() + 20
        while wait(proc.process, 100) != 0:
            if cancelled() or time.monotonic() >= deadline:
                kill(proc.process, 1)
                wait(proc.process, 2000)
                return "stopped" if cancelled() else "native_timeout"
        status = DWORD()
        if not exit_code(proc.process, c.byref(status)):
            return "native_exit"
        return status.value
    finally:
        if proc.thread:
            close(proc.thread)
        if proc.process:
            close(proc.process)
        close(job)
        if attrs:
            K.DeleteProcThreadAttributeList(attrs)


def stage_files(root):
    if set(SDK_HASHES) != {"t2sdk.dll", "py_t2sdk.cp37-win_amd64.pyd"}:
        raise ValueError
    payload = {}
    for sub, manifest in (("Python37", FILES), ("SDK", SDK_HASHES)):
        for name, digest in manifest.items():
            path = local_path(root / sub / name)
            if path.stat().st_size > 16 * 1024**2:
                raise ValueError
            buf = path.read_bytes()
            if sha256(buf).hexdigest() != digest:
                raise ValueError
            payload[name] = buf
    payload["native_child.py"] = local_path(Path(__file__).with_name("native_child.py")).read_bytes()
    return payload


def execute(root):
    try:
        payload = stage_files(root)
    except (OSError, ValueError):
        return "native_hash", []
    if cancelled():
        return "stopped", []
    name = "Delta1.UFX.Check." + os.urandom(12).hex()
    sid = P()
    if create_profile(name, name, name, None, 0, c.byref(sid)) != 0:
        return "box_profile", []
    progress = []
    result = "box_folder"
    try:
        folder = folder_for(sid)
        result = "box_copy"
        for filename, data in payload.items():
            with local_path(folder / filename).open("xb") as stream:
                stream.write(data)
        result = launch(folder, sid)
        marker = local_path(folder / "progress")
        if marker.is_file() and marker.stat().st_size <= 256:
            for line in marker.read_text("ascii").splitlines():
                step, tick = map(int, line.split())
                if step != len(progress) + 1 or step > 5:
                    break
                progress.append(tick)
    except (OSError, ValueError):
        pass
    finally:
        A.FreeSid(sid)
        for _ in range(3):
            if delete_profile(name) == 0:
                break
            time.sleep(0.2)
        else:
            return "box_cleanup", progress
    return result, progress
