"""Exercise private render bookkeeping without starting a Windows process."""

import ctypes
import hashlib
import struct
import wave
from types import SimpleNamespace

import pytest

from fl_studio_mcp.utils import background_render as bg


@pytest.fixture
def job(tmp_path, monkeypatch):
    folder = tmp_path / "混音 1"
    folder.mkdir()
    (folder / "FL64.exe").write_bytes(b"fake")
    source = folder / "Original.flp"
    source.write_bytes(b"FLhd" + struct.pack("<IHHH", 6, 0, 2, 384) + b"FLdt\x01\0\0\0\x7f")
    dest = tmp_path / "bounce.wav"
    payload = source.read_bytes()
    digest = hashlib.sha256(payload).hexdigest()
    api = SimpleNamespace()
    monkeypatch.setattr(bg, "_Windows", lambda: api)
    return SimpleNamespace(
        api=api, source=source, dest=dest, payload=payload, args=(source, digest, dest, folder)
    )


def test_new_output_uses_sibling_and_validates_wav(job):
    def render(app, project, timeout, *, allow_existing_host):
        assert allow_existing_host is False
        assert timeout == 18
        assert app.name == "FL64.exe"
        assert project != job.source and project.parent == job.source.parent
        assert project.read_bytes() == job.payload
        with wave.open(str(project.with_suffix(".wav")), "wb") as audio:
            audio.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
            audio.writeframes(b"\x10\x00\x20\x00" * 128)
        return {"pid": 123}

    job.api.render = render
    result = bg.render_project(*job.args, 18)
    assert result["success"] and result["desktop"] == "private"
    assert result["project_sha256"] == job.args[1]
    assert result["sha256"] == hashlib.sha256(job.dest.read_bytes()).hexdigest()
    assert (result["frames"], result["channels"], result["sample_rate"]) == (128, 2, 44100)
    assert job.source.read_bytes() == job.payload
    assert not list(job.source.parent.glob("FLMCP_*"))


@pytest.mark.parametrize("timeout", [0, -1, float("nan"), float("inf"), 7201])
def test_reject_timeout_before_launch(job, timeout):
    with pytest.raises(ValueError, match="timeout"):
        bg.render_project(*job.args, timeout)


def test_hash_and_fresh_output(job):
    with pytest.raises(ValueError, match="SHA256"):
        bg.render_project(job.source, "0" * 64, job.dest, job.source.parent)
    assert not job.dest.exists()
    job.dest.write_bytes(b"keep")
    with pytest.raises(FileExistsError):
        bg.render_project(*job.args)
    assert job.dest.read_bytes() == b"keep"
    assert not list(job.source.parent.glob("FLMCP_*"))


@pytest.mark.parametrize("error", ["host", "missing", "broken", "timeout", "race"])
def test_bad_render_never_publishes_partial_audio(job, error):
    def render(app, project, timeout, *, allow_existing_host):
        assert allow_existing_host is False
        if error == "host":
            raise RuntimeError("already running")
        audio = project.with_suffix(".wav")
        if error == "broken":
            audio.write_bytes(b"bad")
        if error == "timeout":
            audio.write_bytes(b"partial")
            raise TimeoutError()
        if error == "race":
            job.dest.write_bytes(b"other process")
            with wave.open(str(audio), "wb") as rendered:
                rendered.setparams((1, 2, 44100, 0, "NONE", ""))
                rendered.writeframes(b"\0\0" * 32)
        return {}

    job.api.render = render
    with pytest.raises((RuntimeError, OSError, ValueError)):
        bg.render_project(*job.args)
    assert job.source.read_bytes() == job.payload
    if error == "race":
        assert job.dest.read_bytes() == b"other process"
    else:
        assert not job.dest.exists()
    assert not list(job.source.parent.glob("FLMCP_*"))
    assert not list(job.dest.parent.glob(".fl-export-*"))


def test_never_erases_a_preexisting_cli_wav(job, monkeypatch):
    monkeypatch.setattr(bg.uuid, "uuid4", lambda: SimpleNamespace(hex="known"))
    existing = job.source.parent / "FLMCP_known.wav"
    existing.write_bytes(b"keep")
    with pytest.raises(FileExistsError):
        bg.render_project(*job.args)
    assert existing.read_bytes() == b"keep"
    assert not existing.with_suffix(".flp").exists()


class ProcessAPI:
    current = 4

    def __init__(self):
        self.stopped = []
        self.ticks = 0
        self.priorities = []
        self.status = 0
        self.windows = {4: 0, 8: 3}

    def wait(self, handle, delay):
        assert handle == 111
        if delay:
            self.ticks += 1
        return 0 if self.stopped or self.ticks >= 3 else bg._WAIT_TIMEOUT

    def priority(self, handle, value):
        self.priorities.append((handle, value))
        return True

    def count(self, desktop, pid):
        assert pid == 222
        return self.windows[desktop]

    def code(self, handle, ptr):
        ctypes.cast(ptr, ctypes.POINTER(bg.wt.DWORD))[0] = self.status
        return True

    def stop(self, handle, status):
        self.stopped.append((handle, status))
        return True


def test_monitor_success_checks_priority_and_desktops():
    api = ProcessAPI()
    outcome = bg._monitor(api, SimpleNamespace(process=111, pid=222), 8, 1)
    assert outcome["pid"] == 222
    assert outcome["max_caller_windows"] == 0
    assert outcome["max_private_windows"] == 3
    assert not api.stopped
    assert api.priorities == [(111, bg._IDLE_PRIORITY_CLASS)] * 2


@pytest.mark.parametrize("reason", ["outside", "timeout", "priority", "exit"])
def test_monitor_stops_only_its_live_child(reason):
    api = ProcessAPI()
    if reason == "outside":
        api.windows[4] = 1
    if reason == "priority":
        api.priority = lambda *_: False
    if reason == "exit":
        api.status = 2
    with pytest.raises(TimeoutError if reason == "timeout" else RuntimeError):
        bg._monitor(api, SimpleNamespace(process=111, pid=222), 8, 0 if reason == "timeout" else 2)
    assert api.stopped == ([] if reason == "exit" else [(111, 1)])


@pytest.mark.parametrize("opt", [None, 0, 1, "false", "true"])
def test_coexistence_requires_a_boolean(job, opt):
    with pytest.raises(ValueError, match="allow_existing_host"):
        bg.render_project(*job.args, allow_existing_host=opt)
    assert not job.dest.exists()


def test_opt_in_forwarded_to_new_export(job):
    def render(app, project, timeout, *, allow_existing_host):
        assert allow_existing_host is True
        assert project != job.source
        with wave.open(str(project.with_suffix(".wav")), "wb") as audio:
            audio.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
            audio.writeframes(b"\\x00" * 1024)
        return {"pid": 123, "existing_hosts": 1}

    job.api.render = render
    result = bg.render_project(*job.args, allow_existing_host=True)
    assert result["existing_hosts"] == 1 and result["pid"] == 123


@pytest.mark.parametrize(
    "hosts, allow, busy, failure",
    [
        (0, False, False, None),
        (1, False, False, "already running"),
        (1, True, False, None),
        (1, True, True, "private FL Studio render is active"),
    ],
)
def test_existing_session_and_concurrent_private_export(monkeypatch, hosts, allow, busy, failure):
    api = ProcessAPI()
    closed = []
    started = []
    api.mutex = lambda *_: 17
    api.host_count = lambda: hosts
    api.create = lambda *_: 8
    api.destroy = closed.append
    api.close = closed.append

    def launch(name, app, project):
        assert name.startswith("FLStudioMCP_")
        started.append((app, project))
        return SimpleNamespace(process=111, pid=222)

    api.launch = launch
    monkeypatch.setattr(ctypes, "set_last_error", lambda *_: None, raising=False)
    monkeypatch.setattr(
        ctypes, "get_last_error", lambda: bg._ERROR_ALREADY_EXISTS if busy else 0, raising=False
    )

    def attempt():
        return bg._Windows.render(api, "FL64.exe", "shadow.flp", 10, allow_existing_host=allow)

    if failure:
        with pytest.raises(RuntimeError, match=failure):
            attempt()
        assert started == [] and closed == [17]
    else:
        result = attempt()
        assert result["existing_hosts"] == hosts
        assert result["max_caller_windows"] == 0
        assert started == [("FL64.exe", "shadow.flp")]
        assert closed == [111, 8, 17]
    assert not api.stopped
