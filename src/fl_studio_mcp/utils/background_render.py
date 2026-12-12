"""Native WAV export of an explicit, trusted FLP on a separate Windows desktop.

The render process never receives foreground input. There is no visible-desktop
fallback. FL's own export runs against an adjacent, disposable copy so that
relative sound paths still work and the source project is never saved over.
"""

from __future__ import annotations

import ctypes as ct
import hashlib
import math
import os
import shutil
import subprocess
import time
import uuid
from contextlib import ExitStack, contextmanager
from ctypes import wintypes as wt
from pathlib import Path
from tempfile import TemporaryDirectory

from fl_studio_mcp.utils.project_files_windows import (
    _publish_file,
    inspect_flp,
    inspect_wav,
)

_IDLE_PRIORITY_CLASS = 0x40
_CREATE_NO_WINDOW = 0x08000000
_STARTF_USESHOWWINDOW = 1
_WAIT_TIMEOUT = 258
_ERROR_ALREADY_EXISTS = 183
_ERROR_NO_MORE_FILES = 18
_TH32CS_SNAPPROCESS = 2
_GENERIC_ALL = 0x10000000
_INVALID_HANDLE = ct.c_void_p(-1).value
_HOSTS = {"fl.exe", "fl64.exe", "fl (scaled).exe", "fl64 (scaled).exe"}


class _StartupInfo(ct.Structure):
    _fields_ = [
        ("cb", wt.DWORD),
        ("lpReserved", wt.LPWSTR),
        ("lpDesktop", wt.LPWSTR),
        ("lpTitle", wt.LPWSTR),
        ("dwX", wt.DWORD),
        ("dwY", wt.DWORD),
        ("dwXSize", wt.DWORD),
        ("dwYSize", wt.DWORD),
        ("dwXCountChars", wt.DWORD),
        ("dwYCountChars", wt.DWORD),
        ("dwFillAttribute", wt.DWORD),
        ("dwFlags", wt.DWORD),
        ("wShowWindow", wt.WORD),
        ("cbReserved2", wt.WORD),
        ("lpReserved2", ct.c_void_p),
        ("hStdInput", wt.HANDLE),
        ("hStdOutput", wt.HANDLE),
        ("hStdError", wt.HANDLE),
    ]


class _ProcessInfo(ct.Structure):
    _fields_ = [("process", wt.HANDLE), ("thread", wt.HANDLE), ("pid", wt.DWORD), ("tid", wt.DWORD)]


class _ProcessEntry(ct.Structure):
    _fields_ = [
        ("size", wt.DWORD),
        ("usage", wt.DWORD),
        ("pid", wt.DWORD),
        ("heap", ct.c_size_t),
        ("module", wt.DWORD),
        ("threads", wt.DWORD),
        ("parent", wt.DWORD),
        ("base_priority", wt.LONG),
        ("flags", wt.DWORD),
        ("exe", wt.WCHAR * 260),
    ]


def _bind(dll, name, result, *argtypes):
    function = getattr(dll, name)
    function.restype = result
    function.argtypes = list(argtypes)
    return function


def _require(result):
    if not result:
        raise ct.WinError(ct.get_last_error())
    return result


class _Windows:
    """Only the owning process handle may be used to stop a timed-out render."""

    def __init__(self):
        if os.name != "nt":
            raise RuntimeError("Private-desktop WAV export requires Windows")
        kernel = ct.WinDLL("kernel32", use_last_error=True)
        user = ct.WinDLL("user32", use_last_error=True)
        self.callback = ct.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        self.start = _bind(
            kernel,
            "CreateProcessW",
            wt.BOOL,
            wt.LPCWSTR,
            wt.LPWSTR,
            ct.c_void_p,
            ct.c_void_p,
            wt.BOOL,
            wt.DWORD,
            ct.c_void_p,
            wt.LPCWSTR,
            ct.POINTER(_StartupInfo),
            ct.POINTER(_ProcessInfo),
        )
        self.close = _bind(kernel, "CloseHandle", wt.BOOL, wt.HANDLE)
        self.mutex = _bind(kernel, "CreateMutexW", wt.HANDLE, ct.c_void_p, wt.BOOL, wt.LPCWSTR)
        self.snapshot = _bind(kernel, "CreateToolhelp32Snapshot", wt.HANDLE, wt.DWORD, wt.DWORD)
        args = wt.BOOL, wt.HANDLE, ct.POINTER(_ProcessEntry)
        self.first = _bind(kernel, "Process32FirstW", *args)
        self.next = _bind(kernel, "Process32NextW", *args)
        self.priority = _bind(kernel, "SetPriorityClass", wt.BOOL, wt.HANDLE, wt.DWORD)
        self.wait = _bind(kernel, "WaitForSingleObject", wt.DWORD, wt.HANDLE, wt.DWORD)
        self.stop = _bind(kernel, "TerminateProcess", wt.BOOL, wt.HANDLE, wt.UINT)
        self.code = _bind(kernel, "GetExitCodeProcess", wt.BOOL, wt.HANDLE, ct.POINTER(wt.DWORD))
        self.enum = _bind(user, "EnumDesktopWindows", wt.BOOL, wt.HANDLE, self.callback, wt.LPARAM)
        self.owner = _bind(
            user, "GetWindowThreadProcessId", wt.DWORD, wt.HWND, ct.POINTER(wt.DWORD)
        )
        self.create = _bind(
            user,
            "CreateDesktopW",
            wt.HANDLE,
            wt.LPCWSTR,
            ct.c_void_p,
            ct.c_void_p,
            wt.DWORD,
            wt.DWORD,
            ct.c_void_p,
        )
        self.destroy = _bind(user, "CloseDesktop", wt.BOOL, wt.HANDLE)
        self.current = _require(
            _bind(user, "GetThreadDesktop", wt.HANDLE, wt.DWORD)(
                _bind(kernel, "GetCurrentThreadId", wt.DWORD)()
            )
        )

    def host_count(self) -> int:
        count = 0
        handle = self.snapshot(_TH32CS_SNAPPROCESS, 0)
        if handle == _INVALID_HANDLE:
            raise ct.WinError(ct.get_last_error())
        try:
            entry = _ProcessEntry()
            entry.size = ct.sizeof(entry)
            _require(self.first(handle, ct.byref(entry)))
            while True:
                if entry.exe.casefold() in _HOSTS:
                    count += 1
                if not self.next(handle, ct.byref(entry)):
                    if ct.get_last_error() != _ERROR_NO_MORE_FILES:
                        raise ct.WinError(ct.get_last_error())
                    break
        finally:
            self.close(handle)
        return count

    def count(self, desktop, pid):
        result = 0

        @self.callback
        def count_window(hwnd, _unused):
            nonlocal result
            owner = wt.DWORD()
            self.owner(hwnd, ct.byref(owner))
            if owner.value == pid:
                result += 1
            return True

        ct.set_last_error(0)
        if not self.enum(desktop, count_window, 0) and ct.get_last_error():
            raise ct.WinError(ct.get_last_error())
        return result

    def launch(self, name, app, project):
        info = _StartupInfo()
        info.cb = ct.sizeof(info)
        info.lpDesktop = "WinSta0\\" + name
        info.dwFlags = _STARTF_USESHOWWINDOW
        info.wShowWindow = 0
        child = _ProcessInfo()
        args = [str(app), "/Ewav", "/R", str(project)]
        cmd = ct.create_unicode_buffer(subprocess.list2cmdline(args))
        _require(
            self.start(
                str(app),
                cmd,
                None,
                None,
                False,
                _CREATE_NO_WINDOW | _IDLE_PRIORITY_CLASS,
                None,
                str(app.parent),
                ct.byref(info),
                ct.byref(child),
            )
        )
        self.close(child.thread)
        return child

    def render(self, app, project, timeout, *, allow_existing_host: bool):
        with ExitStack() as stack:
            # Coordinate separate MCP clients as well as calls on this server.
            ct.set_last_error(0)
            guard = _require(self.mutex(None, False, r"Local\FLStudioMCP_PrivateRender"))
            busy = ct.get_last_error() == _ERROR_ALREADY_EXISTS
            stack.callback(self.close, guard)
            if busy:
                raise RuntimeError("Another private FL Studio render is active")
            existing_hosts = self.host_count()
            if existing_hosts and not allow_existing_host:
                raise RuntimeError(
                    "An FL Studio instance is already running. No host was changed or started."
                )
            name = "FLStudioMCP_" + uuid.uuid4().hex
            desktop = _require(self.create(name, None, None, 0, _GENERIC_ALL, None))
            stack.callback(self.destroy, desktop)
            proc = self.launch(name, app, project)
            stack.callback(self.close, proc.process)
            info = _monitor(self, proc, desktop, timeout)
            return {**info, "existing_hosts": existing_hosts}


def _monitor(api, proc, desktop, timeout):
    before = time.monotonic()
    maximum = 0
    try:
        while True:
            state = api.wait(proc.process, 100)
            if state == 0:
                break
            if state != _WAIT_TIMEOUT:
                raise RuntimeError("Cannot confirm the state of the FL Studio export process")
            if time.monotonic() - before >= timeout:
                raise TimeoutError(f"Private FL Studio export exceeded {timeout:g} seconds")
            # FL can change priority during initialization.
            if not api.priority(proc.process, _IDLE_PRIORITY_CLASS):
                if api.wait(proc.process, 0) == 0:
                    break
                raise RuntimeError("Could not keep the export process at idle priority")
            maximum = max(maximum, api.count(desktop, proc.pid))
            if api.count(api.current, proc.pid):
                raise RuntimeError("FL Studio opened a window outside the render desktop")
        status = wt.DWORD()
        _require(api.code(proc.process, ct.byref(status)))
        if status.value:
            raise RuntimeError(f"FL Studio exited with code {status.value}")
        return {
            "pid": proc.pid,
            "elapsed_seconds": round(time.monotonic() - before, 3),
            "max_private_windows": maximum,
            "max_caller_windows": 0,
        }
    finally:
        if api.wait(proc.process, 0) == _WAIT_TIMEOUT:
            # Only our newly launched disposable export process, never an existing FL.
            api.stop(proc.process, 1)
            if api.wait(proc.process, 5000) != 0:
                raise RuntimeError(f"Could not confirm termination of render PID {proc.pid}")


@contextmanager
def _shadow(source, payload):
    # The CLI chooses the WAV name from the project filename. A disposable
    # sibling keeps project-relative assets valid and avoids FL overwrite UI.
    copy = source.with_name("FLMCP_" + uuid.uuid4().hex + ".flp")
    audio = copy.with_suffix(".wav")
    stream = copy.open("xb")
    try:
        with stream:
            stream.write(payload)
        if audio.exists() or audio.is_symlink():
            raise FileExistsError(audio)
        try:
            yield copy, audio
        finally:
            audio.unlink(missing_ok=True)
    finally:
        copy.unlink(missing_ok=True)


def render_project(
    project_path: str,
    expected_sha256: str,
    output_path: str,
    fl_install_dir: str,
    timeout_seconds: float = 300,
    *,
    allow_existing_host: bool = False,
):
    if type(allow_existing_host) is not bool:
        raise ValueError("allow_existing_host must be a boolean")
    if not math.isfinite(timeout_seconds) or not 1 <= timeout_seconds <= 7200:
        raise ValueError("timeout_seconds must be between 1 and 7200")
    src, out, install = map(Path, (project_path, output_path, fl_install_dir))
    if not all(p.is_absolute() for p in (src, out, install)):
        raise ValueError("Use absolute paths for the FLP, WAV output and FL installation")
    if out.suffix.lower() != ".wav" or src.suffix.lower() != ".flp":
        raise ValueError("Expected a local .flp file and a new .wav output")
    if not out.parent.is_dir():
        raise ValueError(f"Output directory does not exist: {out.parent}")
    if out.exists() or out.is_symlink():
        raise FileExistsError(f"Output already exists: {out}")
    src = src.resolve(strict=True)
    if src.suffix.lower() != ".flp" or not src.is_file():
        raise ValueError("Expected an existing FL Studio project file")
    payload = src.read_bytes()
    digest = hashlib.sha256(payload).hexdigest()
    if digest != expected_sha256.lower():
        raise ValueError("FLP SHA256 mismatch")
    app = (install / "FL64.exe").resolve(strict=True)
    if not app.is_file() or app.name.casefold() != "fl64.exe":
        raise ValueError("Expected an installed copy of FL64.exe")
    windows = _Windows()
    with _shadow(src, payload) as (project, audio):
        inspect_flp(project)
        info = windows.render(
            app, project, timeout_seconds, allow_existing_host=allow_existing_host
        )
        if not audio.is_file() or audio.is_symlink():
            raise RuntimeError("FL Studio did not produce a WAV file")
        with TemporaryDirectory(prefix=".fl-export-", dir=out.parent) as directory:
            staged = Path(directory) / "audio.wav"
            shutil.copyfile(audio, staged)
            details = inspect_wav(staged)
            sha = hashlib.sha256()
            with staged.open("rb") as stream:
                for block in iter(lambda: stream.read(1 << 20), b""):
                    sha.update(block)
            _publish_file(staged, out, overwrite=False)
    return {
        "success": True,
        "path": str(out),
        "project_sha256": digest,
        "sha256": sha.hexdigest(),
        "verification": "native_cli_wav",
        "desktop": "private",
        **info,
        **details,
    }
