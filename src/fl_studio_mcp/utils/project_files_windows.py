"""Windows native file operations with disk-based completion checks.

Image-Line documents context-dependent Save As/Ctrl+R shortcuts. The caller must
first focus Playlist through the MIDI controller; sending keys is not completion.
"""

from __future__ import annotations

import ctypes
import os
import re
import struct
import time
import uuid
from pathlib import Path

from fl_studio_mcp.utils.windows_ui import FLWindows

AUDIO_SUFFIXES = {".wav", ".wave", ".aif", ".aiff", ".flac", ".mp3", ".ogg"}


def input_audio_path(value: str) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute() or any(character in value for character in "\r\n\x00"):
        raise ValueError("An absolute audio file path is required")
    path = path.resolve(strict=True)
    if not path.is_file() or path.suffix.casefold() not in AUDIO_SUFFIXES:
        raise ValueError("Expected an existing WAV, AIFF, FLAC, MP3 or OGG audio file")
    return path


def output_path(value: str, suffix: str, overwrite: bool = False) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute() or any(character in value for character in "\r\n\x00"):
        raise ValueError("An explicit absolute output path is required")
    path = path.resolve(strict=False)
    if path.suffix.casefold() != suffix:
        raise ValueError("Output filename must end in " + suffix)
    if not path.parent.is_dir():
        raise ValueError("The output parent directory must already exist")
    if path.exists() and (not path.is_file() or not overwrite):
        raise FileExistsError("Output already exists; pass overwrite=True explicitly: " + str(path))
    return path


def inspect_flp(path: Path) -> dict:
    size = path.stat().st_size
    with path.open("rb") as stream:
        head = stream.read(14)
        if len(head) != 14 or head[:4] != b"FLhd" or struct.unpack("<I", head[4:8])[0] != 6:
            raise ValueError("Output is not a complete FL Studio FLP header")
        format_id, channel_count, ppq = struct.unpack("<HHH", head[8:14])
        if format_id != 0 or ppq == 0:
            raise ValueError("Unexpected FLP format or timing header")
        data_head = stream.read(8)
        if len(data_head) != 8 or data_head[:4] != b"FLdt":
            raise ValueError("FLP has no event-data chunk")
        declared = struct.unpack("<I", data_head[4:])[0]
        if declared == 0 or 22 + declared > size:
            raise ValueError("FLP event-data chunk is incomplete")
    return {"format": "flp", "bytes": size, "header_channel_count": channel_count, "ppq": ppq}


WAV_FORMATS = {
    "pcm16": (16, 1, "16Bit int"),
    "pcm24": (24, 1, "24Bit int"),
    "float32": (32, 3, "32Bit float"),
}


def validate_wav_format(value):
    if value is not None and (not isinstance(value, str) or value not in WAV_FORMATS):
        raise ValueError("wav_format must be pcm16, pcm24, float32 or omitted")


def verify_wav_format(details, requested):
    if requested is None:
        return
    bits, tag, _ = WAV_FORMATS[requested]
    if (details["bits_per_sample"] != bits or details["valid_bits_per_sample"] != bits
            or details["sample_format_tag"] != tag
            or details["audio_format"] != ("pcm" if tag == 1 else "float")):
        raise RuntimeError("Native WAV header does not match requested " + requested)


def inspect_wav(path: Path) -> dict:
    size = path.stat().st_size
    with path.open("rb") as stream:
        header = stream.read(12)
        if len(header) != 12 or header[:4] != b"RIFF" or header[8:] != b"WAVE":
            raise ValueError("Expected a standard RIFF/WAVE output")
        declared_size = struct.unpack("<I", header[4:8])[0] + 8
        if declared_size != size:
            raise ValueError("WAV RIFF length does not match the completed file")
        fmt = None
        data_bytes = 0
        position = 12
        while position + 8 <= size:
            stream.seek(position)
            kind, length = struct.unpack("<4sI", stream.read(8))
            end = position + 8 + length
            if end > size:
                raise ValueError("WAV contains an incomplete chunk")
            if kind == b"fmt ":
                raw = stream.read(min(length, 64))
                if len(raw) < 16:
                    raise ValueError("WAV format chunk is incomplete")
                tag, channels, rate, byte_rate, alignment, bits = struct.unpack("<HHIIHH", raw[:16])
                format_tag = tag
                valid_bits = bits
                if tag == 0xFFFE:
                    if len(raw) < 40 or struct.unpack("<H", raw[16:18])[0] < 22:
                        raise ValueError("WAV extensible format chunk is incomplete")
                    valid_bits = struct.unpack("<H", raw[18:20])[0]
                    tag = struct.unpack("<I", raw[24:28])[0]
                    if raw[28:40] != bytes.fromhex("00001000800000aa00389b71"):
                        raise ValueError("Unsupported WAV extensible subtype GUID")
                if tag not in (1, 3) or channels < 1 or rate < 1 or alignment < 1:
                    raise ValueError("Unsupported or invalid WAV sample format")
                if bits not in (8, 16, 24, 32, 64) or alignment != channels * bits // 8:
                    raise ValueError("Invalid WAV sample alignment")
                if byte_rate != rate * alignment:
                    raise ValueError("Invalid WAV byte rate")
                if not 1 <= valid_bits <= bits or (tag == 3 and (
                    bits not in (32, 64) or valid_bits != bits
                )):
                    raise ValueError("Invalid WAV valid bits or IEEE float container")
                fmt = (tag, channels, rate, alignment, bits, valid_bits)
            elif kind == b"data":
                data_bytes += length
            position = end + (length & 1)
        if position != size:
            raise ValueError("WAV contains an incomplete chunk header or padding")
        if fmt is None or data_bytes == 0 or data_bytes % fmt[3]:
            raise ValueError("WAV contains no complete audio frames")
    frames = data_bytes // fmt[3]
    return {
        "format": "wav",
        "bytes": size,
        "audio_format": "pcm" if fmt[0] == 1 else "float",
        "format_tag": format_tag,
        "sample_format_tag": fmt[0],
        "channels": fmt[1],
        "sample_rate": fmt[2],
        "bits_per_sample": fmt[4],
        "valid_bits_per_sample": fmt[5],
        "frames": frames,
        "duration_seconds": frames / fmt[2],
    }


def _stable_file(path, inspect, deadline, *, newer_than=None, complete=None):
    previous = None
    stable_since = None
    last_error = "Output has not appeared"
    while time.monotonic() < deadline:
        try:
            value = path.stat()
            fingerprint = (value.st_size, value.st_mtime_ns)
            if newer_than is not None and fingerprint == newer_than:
                last_error = "Existing output has not been updated"
            elif fingerprint == previous:
                if stable_since is not None and time.monotonic() - stable_since >= 0.4:
                    result = inspect(path)
                    if complete is None or complete():
                        return result
            else:
                previous, stable_since = fingerprint, time.monotonic()
            last_error = "Output is still being written or its dialog is active"
        except (OSError, ValueError) as exc:
            last_error = str(exc)
        time.sleep(0.1)
    raise TimeoutError("Output completion could not be verified: " + last_error)


def _file_dialog(windows, existing, deadline):
    while time.monotonic() < deadline:
        windows.require_foreground()
        candidates = []
        for hwnd in windows.windows():
            if hwnd in existing or hwnd == windows.root:
                continue
            cls = windows.class_name(hwnd)
            title = windows.text(hwnd).casefold()
            if cls == "#32770":
                # Windows file dialogs follow the OS locale, even when FL uses
                # English. Identify their filename field and IDOK, not the title.
                try:
                    _filename_edit(windows, hwnd)
                    if _dialog_button(windows, hwnd, 1) is not None:
                        candidates.append(hwnd)
                except RuntimeError:
                    continue
            elif ("file" in cls.casefold() or "dialog" in cls.casefold()) and any(
                word in title for word in ("save", "open", "sample", "export", "render")
            ):
                candidates.append(hwnd)
        if len(candidates) == 1:
            return candidates[0]
        if len(candidates) > 1:
            raise RuntimeError("More than one new FL Studio file dialog is open")
        time.sleep(0.05)
    raise RuntimeError("Expected FL Studio file dialog did not open")


def _control_id(windows, hwnd):
    windows.user.GetDlgCtrlID.argtypes = [ctypes.c_void_p]
    windows.user.GetDlgCtrlID.restype = ctypes.c_int
    return windows.user.GetDlgCtrlID(hwnd)


def _uia_automation_id(hwnd, expected_pid=None):
    """Read one native element property through Windows' IUIAutomation COM API."""
    ole = ctypes.WinDLL("ole32")
    automation = ctypes.WinDLL("oleaut32")
    pointer = ctypes.c_void_p
    guid_type = ctypes.c_ubyte * 16
    ole.CoInitializeEx.argtypes = [pointer, ctypes.c_ulong]
    ole.CoInitializeEx.restype = ctypes.c_long
    ole.CoCreateInstance.argtypes = [
        ctypes.POINTER(guid_type),
        pointer,
        ctypes.c_ulong,
        ctypes.POINTER(guid_type),
        ctypes.POINTER(pointer),
    ]
    ole.CoCreateInstance.restype = ctypes.c_long
    automation.SysFreeString.argtypes = [pointer]
    initialized = ole.CoInitializeEx(None, 0)
    if initialized < 0 and initialized != -2147417850:  # RPC_E_CHANGED_MODE uses existing COM.
        raise RuntimeError("Windows UI Automation initialization failed")
    client, element, value = pointer(), pointer(), pointer()

    def method(instance, slot, result_type, *arguments):
        table = ctypes.cast(instance, ctypes.POINTER(ctypes.POINTER(pointer))).contents
        return ctypes.WINFUNCTYPE(result_type, pointer, *arguments)(table[slot])

    try:
        clsid = guid_type.from_buffer_copy(
            uuid.UUID("ff48dba4-60ef-4201-aa87-54103eef594e").bytes_le
        )
        iid = guid_type.from_buffer_copy(uuid.UUID("30cbe57d-d9d0-452a-ab13-7ac5ac4825ee").bytes_le)
        if (
            ole.CoCreateInstance(
                ctypes.byref(clsid), None, 1, ctypes.byref(iid), ctypes.byref(client)
            )
            < 0
        ):
            raise RuntimeError("Windows UI Automation client is unavailable")
        # IUIAutomation::ElementFromHandle, IUIAutomationElement::get_CurrentAutomationId.
        if (
            method(client, 6, ctypes.c_long, pointer, ctypes.POINTER(pointer))(
                client, hwnd, ctypes.byref(element)
            )
            < 0
        ):
            raise RuntimeError("Cannot inspect the native confirmation control")
        actual_pid = ctypes.c_int()
        if (
            method(element, 20, ctypes.c_long, ctypes.POINTER(ctypes.c_int))(
                element, ctypes.byref(actual_pid)
            )
            < 0
        ):
            raise RuntimeError("Cannot verify the native confirmation process")
        if expected_pid is not None and actual_pid.value != expected_pid:
            raise RuntimeError("Native confirmation process identity changed")
        if (
            method(element, 29, ctypes.c_long, ctypes.POINTER(pointer))(
                element, ctypes.byref(value)
            )
            < 0
        ):
            raise RuntimeError("Cannot read the native confirmation control identity")
        return ctypes.wstring_at(value) if value else ""
    finally:
        if value:
            automation.SysFreeString(value)
        for instance in (element, client):
            if instance:
                method(instance, 2, ctypes.c_ulong)(instance)
        if initialized >= 0:
            ole.CoUninitialize()


def _dialog_button(windows, dialog, control_id):
    matches = []
    for hwnd in windows.children(dialog):
        if windows.class_name(hwnd).casefold() != "button":
            continue
        native_id = _control_id(windows, hwnd)
        if native_id == control_id or (
            native_id == 0
            and control_id in (6, 7)
            and _uia_automation_id(hwnd, windows.process_id) == "CommandButton_" + str(control_id)
        ):
            matches.append(hwnd)
    if len(matches) > 1:
        raise RuntimeError("Ambiguous standard file-dialog button")
    return matches[0] if matches else None


def _filename_edit(windows, dialog):
    edits = [
        hwnd
        for hwnd in windows.children(dialog)
        if windows.class_name(hwnd).casefold() in ("edit", "tedit")
    ]
    preferred = [hwnd for hwnd in edits if _control_id(windows, hwnd) in (1001, 1152, 1148)]
    if len(preferred) == 1:
        return preferred[0]
    if len(edits) == 1:
        return edits[0]
    raise RuntimeError("Cannot identify the File name field in the FL Studio file dialog")


def _submit_filename(windows, dialog, path, button):
    edit = _filename_edit(windows, dialog)
    windows.set_text(edit, str(path))
    if windows.text(edit) != str(path):
        raise RuntimeError("File dialog did not accept the exact requested pathname")
    standard = (
        _dialog_button(windows, dialog, 1) if windows.class_name(dialog) == "#32770" else None
    )
    buttons = (
        [standard]
        if standard is not None
        else [
            hwnd
            for hwnd in windows.children(dialog)
            if windows.text(hwnd).replace("&", "").strip().casefold() == button.casefold()
        ]
    )
    if len(buttons) != 1:
        raise RuntimeError("Cannot identify the file dialog " + button + " button")
    left, top, right, bottom = windows.rect(buttons[0])
    windows.click(((left + right) / 2, (top + bottom) / 2))


def _confirm_overwrite(windows, path, excluded, save_dialog=None):
    matches = []
    filename = re.compile(r"(?<![\w.-])" + re.escape(path.name) + r"(?![\w.-])", re.IGNORECASE)
    for hwnd in windows.windows(class_name="#32770"):
        if hwnd in excluded:
            continue
        children = windows.children(hwnd)
        message = " ".join(
            windows.text(child)
            for child in children
            if windows.class_name(child).casefold() == "static"
        )
        if not message:
            message = " ".join(windows.text(child) for child in children)
        if not filename.search(message):
            from fl_studio_mcp.utils.arrangement_windows import _scan

            message = " ".join(record["text"] for record in _scan(windows, hwnd))
        if not filename.search(message):
            continue
        yes = _dialog_button(windows, hwnd, 6)  # IDYES is independent of OS locale.
        no = _dialog_button(windows, hwnd, 7)
        if yes is not None and no is not None:
            matches.append((hwnd, yes))
    if len(matches) > 1:
        raise RuntimeError("More than one matching overwrite confirmation is open")
    if not matches:
        return False
    hwnd, yes = matches[0]
    left, top, right, bottom = windows.rect(yes)
    point = ((left + right) / 2, (top + bottom) / 2)
    windows._check_point(hwnd, point)
    windows.click(point)
    return True


def save_current_project(conn, expected_project: str, timeout: float) -> dict:
    if (not expected_project.casefold().endswith(".flp")
            or Path(expected_project).name != expected_project
            or any(value in expected_project for value in ('/', '\\', '\0', '\r', '\n'))):
        raise ValueError("expected_project must be the current .flp basename")
    with FLWindows(activate=False) as windows:
        title = windows.text(windows.root)
        if not title.startswith(expected_project + " - FL Studio"):
            raise RuntimeError("FL project title does not match the expected project")
        deadline = time.monotonic() + timeout
        try:
            reply = conn.send_command("projectFiles.saveCurrent", timeout=min(timeout, 4))
            if not reply.get("success"):
                raise RuntimeError(reply.get("error", "FL did not accept the current-project save"))
            save_status = "already_saved" if reply.get("status") == "already_saved" else "saved"
            while (remaining := deadline - time.monotonic()) > 0:
                state = conn.send_command("projectFiles.status", timeout=min(remaining, 4))
                if windows.text(windows.root) != title:
                    raise RuntimeError("FL project title changed during save")
                if (state.get("success") and state.get("changed") == 0
                        and not state.get("popup_open")):
                    return {
                        "success": True,
                        "status": save_status,
                        "project_basename": expected_project,
                        "project_changed": False,
                        "verification": "matching_project_window_and_clean_project",
                    }
                time.sleep(0.05)
            raise TimeoutError("FL Studio did not confirm a clean saved project")
        except (OSError, RuntimeError) as exc:
            return {
                "success": False,
                "status": "unknown",
                "error": str(exc),
                "inspect_project_before_retry": True,
            }


def save_project_file(path: Path, overwrite: bool, timeout: float) -> dict:
    started = time.monotonic()
    before = None
    if path.exists():
        value = path.stat()
        before = value.st_size, value.st_mtime_ns
    with FLWindows() as windows:
        existing = set(windows.windows())
        windows.press("ctrl+shift+s")
        dialog = _file_dialog(windows, existing, min(started + timeout, time.monotonic() + 8))
        if path.exists() and not overwrite:
            raise FileExistsError(
                "Destination appeared while Save As was open; nothing overwritten"
            )
        _submit_filename(windows, dialog, path, "Save")
        if overwrite:
            deadline = min(started + timeout, time.monotonic() + 2)
            while time.monotonic() < deadline:
                if _confirm_overwrite(windows, path, existing | {dialog}, save_dialog=dialog):
                    break
                if dialog not in windows.windows() and path.exists():
                    current = path.stat()
                    if (current.st_size, current.st_mtime_ns) != before:
                        break
                time.sleep(0.05)
        details = _stable_file(
            path,
            inspect_flp,
            started + timeout,
            newer_than=before,
            complete=lambda: dialog not in windows.windows(),
        )
    details.update(path=str(path), status="saved", overwrite=overwrite)
    return details


def _render_window(windows, existing, deadline):
    while time.monotonic() < deadline:
        matches = []
        for hwnd in windows.windows():
            if hwnd == windows.root or hwnd in existing:
                continue
            if windows.class_name(hwnd) == "TWAVRenderForm":
                matches.append(hwnd)
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise RuntimeError("More than one render dialog is open")
        time.sleep(0.05)
    raise RuntimeError("FL Studio render options did not open")


def inspect_render_state(expected_pid: int, expected_project: str) -> dict:
    """Inspect only the render form owned by an explicitly identified FL instance."""
    from fl_studio_mcp.utils.arrangement_windows import _scan

    if not expected_project.endswith(".flp") or Path(expected_project).name != expected_project:
        raise ValueError("expected_project must be the current .flp basename")
    with FLWindows(activate=False) as windows:
        if windows.process_id != expected_pid:
            raise RuntimeError("FL process identity mismatch")
        title = windows.text(windows.root)
        if not title.startswith(expected_project + " - FL Studio"):
            raise RuntimeError("FL project title does not match the expected project")
        forms = windows.windows(class_name="TWAVRenderForm")
        if len(forms) > 1:
            raise RuntimeError("More than one render dialog is open")
        records = []
        for dialog in forms:
            controls = [
                {"hwnd": child, "class": windows.class_name(child),
                 "text": windows.text(child), "rect": windows.rect(child)}
                for child in windows.children(dialog)
            ]
            panels = windows.children(dialog, class_name="TVectorPanel", title="Project type")
            start_visible, abort_visible = _render_buttons(windows, dialog, controls)
            records.append({
                "hwnd": dialog, "title": windows.text(dialog), "rect": windows.rect(dialog),
                "controls": controls,
                "start_visible": start_visible,
                "abort_visible": abort_visible,
                "project_type_records": _scan(windows, panels[0]) if len(panels) == 1 else [],
            })
        return {"success": True, "pid": expected_pid, "project_window_title": title,
                "render_dialogs": records, "read_only": True}


def cancel_unstarted_render(expected_pid, expected_project, expected_hwnd, staging_directory):
    """Close only a witnessed, unstarted render form; never abort an active render."""
    directory = Path(staging_directory).resolve(strict=True)
    if not directory.is_dir() or not re.fullmatch(r"\.mcp-render-[0-9a-f]{32}", directory.name):
        raise ValueError("Expected the specific private staging directory of this export")
    evidence = inspect_render_state(expected_pid, expected_project)
    forms = evidence["render_dialogs"]
    if len(forms) != 1 or forms[0]["hwnd"] != expected_hwnd:
        raise RuntimeError("The witnessed render dialog changed")
    with FLWindows() as windows:
        if windows.process_id != expected_pid:
            raise RuntimeError("FL process identity mismatch")
        for _ in range(2):
            if windows.windows(class_name="TWAVRenderForm") != [expected_hwnd]:
                raise RuntimeError("Render dialog identity changed before cancellation")
            if "render.wav" not in windows.text(expected_hwnd):
                raise RuntimeError("Render output caption does not match this staging filename")
            if not _has_label(windows, expected_hwnd, "Start") or _has_label(
                windows, expected_hwnd, "Abort"
            ):
                raise RuntimeError("Render is active or its idle state is uncertain; not closed")
            if list(directory.iterdir()):
                raise RuntimeError("Staged output exists; render may have started; not closed")
            time.sleep(0.15)
        # WM_CLOSE targets this verified owned form, not the main window or an Escape recipient.
        windows.user.SendMessageW(expected_hwnd, 0x0010, 0, 0)
        deadline = time.monotonic() + 3
        while expected_hwnd in windows.windows() and time.monotonic() < deadline:
            time.sleep(0.05)
        if expected_hwnd in windows.windows():
            raise RuntimeError("The identified idle render dialog did not close")
    return {"success": True, "status": "cancelled_before_start", "pid": expected_pid,
            "closed_hwnd": expected_hwnd, "evidence": evidence,
            "staging_directory": str(directory)}


def _label_controls(windows, dialog, label):
    return [
        hwnd
        for hwnd in windows.children(dialog)
        if windows.text(hwnd).replace("&", "").strip().casefold() == label.casefold()
    ]


def _render_button_words(windows, dialog):
    from fl_studio_mcp.utils.arrangement_windows import _scan

    left, top, right, bottom = windows.rect(dialog)
    records = _scan(windows, dialog, (left, max(top, bottom - 85), right, bottom))
    return [word for record in records for word in record["words"]]


def _render_buttons(windows, dialog, controls):
    native = {control["text"].replace("&", "").strip().casefold() for control in controls}
    labels = ("start", "abort")
    if all(label in native for label in labels):
        return True, True
    try:
        visible = [word["text"].casefold() for word in _render_button_words(windows, dialog)]
    except RuntimeError:
        visible = []
    return tuple(label in native or visible.count(label) == 1 for label in labels)


def _render_button_point(windows, dialog, label):
    words = [
        word
        for word in _render_button_words(windows, dialog)
        if word["text"].casefold() == label.casefold()
    ]
    if len(words) != 1:
        raise RuntimeError("Cannot identify the render " + label + " button uniquely")
    left, top, right, bottom = words[0]["rect"]
    return ((left + right) / 2, (top + bottom) / 2)


def _has_label(windows, dialog, label):
    if _label_controls(windows, dialog, label):
        return True
    try:
        if label in ("Start", "Abort"):
            _render_button_point(windows, dialog, label)
        else:
            windows.find_text(dialog, label)
        return True
    except RuntimeError:
        return False


def _click_label(windows, dialog, label):
    controls = _label_controls(windows, dialog, label)
    if len(controls) == 1:
        left, top, right, bottom = windows.rect(controls[0])
        windows.click(((left + right) / 2, (top + bottom) / 2))
    elif controls:
        raise RuntimeError("Ambiguous render control: " + label)
    else:
        if label in ("Start", "Abort"):
            point = _render_button_point(windows, dialog, label)
            windows._check_point(dialog, point)
            windows.click(point)
        else:
            windows.click_text(dialog, label)


def _render_complete(windows, dialog):
    if dialog not in windows.windows():
        return True
    return not _has_label(windows, dialog, "Abort") and _has_label(windows, dialog, "Start")


def _render_choice_once(windows, dialog, label, allowed):
    from fl_studio_mcp.utils.arrangement_windows import _scan

    panels = windows.children(dialog, class_name="TVectorPanel", title="Project type")
    if len(panels) != 1:
        raise RuntimeError("Cannot identify the render Project type panel")
    words = [word for record in _scan(windows, panels[0]) for word in record["words"]]
    choices = []
    labels = [w for w in words if w["text"].casefold().rstrip(":") == label.casefold()]
    for anchor in labels:
        x1, y1, x2, y2 = anchor["rect"]
        row = sorted(
            [w for w in words if 0 <= w["rect"][0] - x2 < 145
             and abs((w["rect"][1] + w["rect"][3] - y1 - y2) / 2) < 8],
            key=lambda word: word["rect"][0],
        )
        tokens = [word["text"].casefold() for word in row]
        for value in allowed:
            target = value.casefold().split()
            if tokens[:len(target)] != target:
                continue
            matched = row[:len(target)]
            choices.append((value, ((matched[0]["rect"][0] + matched[-1]["rect"][2]) / 2,
                                     (matched[0]["rect"][1] + matched[0]["rect"][3]) / 2)))
    if len(choices) != 1:
        raise RuntimeError("Cannot read the exact render " + label + " value")
    return choices[0]


def _stable_render_choice(windows, dialog, label, allowed):
    deadline = time.monotonic() + 4
    previous = None
    while True:
        try:
            actual = _render_choice_once(windows, dialog, label, allowed)
            if previous == actual[0]:
                return actual
            previous = actual[0]
        except RuntimeError:
            previous = None
        if time.monotonic() >= deadline:
            raise RuntimeError("Cannot stably read the exact render " + label + " value")
        time.sleep(0.1)


def _render_mode(windows, dialog):
    return _stable_render_choice(
        windows, dialog, "Mode", ("Pattern", "Full song", "Song selection")
    )


def _set_render_tail(windows, dialog):
    allowed = ("Cut remainder", "Leave remainder", "Wrap remainder")
    actual, point = _stable_render_choice(windows, dialog, "Tail", allowed)
    if actual != "Leave remainder":
        windows._check_point(dialog, point)
        windows.click(point)
        windows.choose_menu("Leave remainder")
    if _stable_render_choice(windows, dialog, "Tail", allowed)[0] != "Leave remainder":
        raise RuntimeError("FL Studio did not confirm Leave remainder")
    return "Leave remainder"


def _set_render_scope(windows, dialog, scope):
    expected = {
        "pattern": "Pattern",
        "full_song": "Full song",
        "current_selection": "Song selection",
    }[scope]
    actual, point = _render_mode(windows, dialog)
    if actual == expected:
        return expected
    windows._check_point(dialog, point)
    windows.click(point)
    windows.choose_menu(expected)
    if _render_mode(windows, dialog)[0] != expected:
        raise RuntimeError("FL Studio did not apply the requested render mode")
    return expected


def _wav_format_once(windows, dialog):
    from fl_studio_mcp.utils.arrangement_windows import _normal, _scan

    panels = windows.children(dialog, class_name="TVectorPanel", title="Output format")
    if len(panels) != 1:
        raise RuntimeError("Expected one native render Output format panel")
    records = _scan(windows, panels[0])
    labels = [r for r in records if _normal(r["text"]) == "wavbitdepth"]
    if len(labels) != 1:
        raise RuntimeError("Cannot identify the WAV bit depth label uniquely")
    x1, y1, x2, y2 = labels[0]["rect"]
    words = sorted([
        w for r in records for w in r["words"]
        if 0 <= w["rect"][0] - x2 < 80
        and abs((w["rect"][1] + w["rect"][3] - y1 - y2) / 2) < 8
    ], key=lambda w: w["rect"][0])
    text = _normal(" ".join(w["text"] for w in words))
    # Actual FL26 caption OCR maps B to 3/8; preserve the numeric depth and
    # int/float discriminator and accept ONLY these three explicit format labels.
    matches = [key for key, (_, _, label) in WAV_FORMATS.items()
               if text in {_normal(label), _normal(label).replace("bit", "3it"),
                           _normal(label).replace("bit", "8it")}]
    if len(matches) != 1 or not words:
        raise RuntimeError("Cannot read the exact WAV format label: " + text)
    return matches[0], ((words[0]["rect"][0] + words[-1]["rect"][2]) / 2,
                        (words[0]["rect"][1] + words[0]["rect"][3]) / 2)


def _stable_wav_format(windows, dialog):
    previous = None
    deadline = time.monotonic() + 4
    while True:
        try:
            current = _wav_format_once(windows, dialog)
            if previous == current[0]:
                return current
            previous = current[0]
        except RuntimeError:
            previous = None
        if time.monotonic() >= deadline:
            raise RuntimeError("Cannot stably read the exact WAV format")
        time.sleep(0.1)


def _set_wav_format(windows, dialog, requested):
    current, point = _stable_wav_format(windows, dialog)
    if current != requested:
        windows._check_point(dialog, point)
        windows.click(point)
        windows.choose_menu(WAV_FORMATS[requested][2])
    actual, _ = _stable_wav_format(windows, dialog)
    if actual != requested:
        raise RuntimeError("FL did not confirm requested WAV format " + requested)
    return actual


def _publish_file(staged, destination, overwrite):
    # Both paths are on the same filesystem. The final path must never contain a
    # partial copy, including when a competing writer creates it during rendering.
    if overwrite:
        os.replace(staged, destination)
    elif os.name == "nt":
        os.rename(staged, destination)  # Windows rename refuses existing targets.
    else:
        os.link(staged, destination)  # Atomic exclusive publication for offline tests.
        staged.unlink()


class RenderOperationError(RuntimeError):
    def __init__(self, message, details):
        super().__init__(message)
        self.details = details


def restore_closed_render_format(conn, state, parent_directory):
    """Restore only WAV depth after a completed render auto-closes its form.

    Opens one new, private idle export form and never presses Start. The caller
    must have independently verified the completed staged WAV before invoking.
    """
    restoration = {"attempted": True, "success": False, "additional_renders": 0}
    state["wav_format_restoration"] = restoration
    caps = conn.send_command("system.getCapabilities")
    transport = conn.send_command("transport.getStatus")
    if (not caps.get("success") or not caps.get("safe_to_edit") or caps.get("popup_open")
            or not transport.get("success") or transport["is_playing"]
            or transport["is_recording"]):
        raise RuntimeError("Cannot restore export format while the host is not idle and editable")
    # The export may auto-close while FL is returning focus to its main form.
    # Establish host Playlist focus through the existing MIDI semantic action
    # before requiring native foreground; do not activate a stale modal context.
    restoration["stage"] = "host_playlist_focus"
    with FLWindows(activate=False) as inspection:
        if (inspection.process_id != state["pid"] or not inspection.text(
            inspection.root
        ).startswith(state["project_basename"] + " - FL Studio")
                or inspection.windows(class_name="TWAVRenderForm")):
            raise RuntimeError("Project/render identity changed before restoring format")
    focused = conn.send_command("projectFiles.prepare", {"target": "playlist"})
    if not focused.get("success"):
        raise RuntimeError("Host refused Playlist focus for WAV format restoration")
    _wait_focus(conn, "playlist", time.monotonic() + 3)
    time.sleep(0.2)
    restoration["stage"] = "native_playlist_foreground"
    with FLWindows() as windows:
        if (windows.process_id != state["pid"] or not windows.text(windows.root).startswith(
            state["project_basename"] + " - FL Studio"
        ) or windows.windows(class_name="TWAVRenderForm")):
            raise RuntimeError("Project identity or render state changed before format restoration")
        staging = Path(parent_directory) / (".mcp-render-" + uuid.uuid4().hex)
        staging.mkdir()
        restoration["staging_directory"] = str(staging)
        restoration["stage"] = "open_idle_options"
        existing = set(windows.windows())
        windows.press("ctrl+r")
        dialog = _file_dialog(windows, existing, time.monotonic() + 8)
        _submit_filename(windows, dialog, staging / "render.wav", "Save")
        options = _render_window(windows, existing | {dialog}, time.monotonic() + 10)
        restoration["options_hwnd"] = options
        if (not _has_label(windows, options, "Start")
                or _has_label(windows, options, "Abort") or list(staging.iterdir())):
            raise RuntimeError("Format restoration requires the witnessed unstarted render form")
        current = _stable_wav_format(windows, options)[0]
        if current != state["wav_format_requested"]:
            raise RuntimeError("Current WAV setting changed outside this export")
        actual = _set_wav_format(windows, options, state["wav_format_before"])
    cancelled = cancel_unstarted_render(
        state["pid"], state["project_basename"], options, str(staging)
    )
    restoration.update(success=True, actual=actual, idle_form_cancelled=cancelled["success"],
                       strategy="one_verified_idle_form_without_render", stage="complete")
    return restoration


def render_wav_file(
    conn, path: Path, overwrite: bool, timeout: float, scope: str, wav_format=None,
) -> dict:
    validate_wav_format(wav_format)
    state = {"render_started_or_attempted": False}
    try:
        if wav_format is None:
            return _render_wav_file(conn, path, overwrite, timeout, scope, state)
        return _render_wav_file(conn, path, overwrite, timeout, scope, state, wav_format)
    except (OSError, ValueError, RuntimeError, TimeoutError) as exc:
        recovery = {"status": "not_attempted", "success": False}
        if state.get("options_hwnd") and not state["render_started_or_attempted"]:
            if ("wav_format_before" in state
                    and state["wav_format_before"] != state["wav_format_requested"]):
                restoration = state["wav_format_restoration"]
                restoration["attempted"] = True
                try:
                    with FLWindows() as windows:
                        hwnd = state["options_hwnd"]
                        if (windows.process_id != state["pid"]
                                or not windows.text(windows.root).startswith(
                                    state["project_basename"] + " - FL Studio"
                                ) or windows.windows(class_name="TWAVRenderForm") != [hwnd]
                                or not _has_label(windows, hwnd, "Start")
                                or _has_label(windows, hwnd, "Abort")
                                or list(Path(state["staging_directory"]).iterdir())):
                            raise RuntimeError("WAV format restoration requires known idle render")
                        actual = _set_wav_format(windows, hwnd, state["wav_format_before"])
                        restoration.update(success=True, actual=actual)
                except (OSError, ValueError, RuntimeError) as restore_error:
                    restoration.update(success=False, error=str(restore_error))
            try:
                recovery = cancel_unstarted_render(
                    state["pid"], state["project_basename"], state["options_hwnd"],
                    state["staging_directory"],
                )
            except (OSError, ValueError, RuntimeError) as recovery_error:
                recovery["error"] = str(recovery_error)
        state["recovery"] = recovery
        raise RenderOperationError(str(exc), state) from exc


def _render_wav_file(conn, path, overwrite, timeout, scope, state, wav_format=None):
    started = time.monotonic()
    restore_format = False
    reopen_for_format_restore = False
    staging = path.parent / (".mcp-render-" + uuid.uuid4().hex)
    staging.mkdir()
    state["staging_directory"] = str(staging)
    staged = staging / "render.wav"
    with FLWindows() as windows:
        state["pid"] = windows.process_id
        state["project_basename"] = windows.text(windows.root).split(" - FL Studio")[0]
        # Explicit render Mode chooses Full song without changing the Playlist selection.
        existing = set(windows.windows())
        windows.press("ctrl+r")
        dialog = _file_dialog(windows, existing, min(started + timeout, time.monotonic() + 8))
        _submit_filename(windows, dialog, staged, "Save")
        options = _render_window(
            windows, existing | {dialog}, min(started + timeout, time.monotonic() + 10)
        )
        state["options_hwnd"] = options
        render_mode = _set_render_scope(windows, options, scope)
        render_tail = _set_render_tail(windows, options)
        if wav_format is not None:
            before_format = _stable_wav_format(windows, options)[0]
            restore_format = before_format != wav_format
            state["wav_format_before"] = before_format
            state["wav_format_requested"] = wav_format
            state["wav_format_restoration"] = {"attempted": False, "success": not restore_format}
            if restore_format:
                _set_wav_format(windows, options, wav_format)
            else:
                state["wav_format_restoration"].update(
                    actual=before_format, strategy="already_requested_format"
                )
        state["render_started_or_attempted"] = True
        _click_label(windows, options, "Start")
        details = _stable_file(
            staged,
            inspect_wav,
            started + timeout,
            complete=lambda: _render_complete(windows, options),
        )
        if options in windows.windows():
            if not _render_complete(windows, options):
                raise RuntimeError("Render form is not terminal; refusing to close it")
            if restore_format:
                state["wav_format_restoration"]["attempted"] = True
                _set_wav_format(windows, options, state["wav_format_before"])
                state["wav_format_restoration"].update(
                    success=True, actual=state["wav_format_before"]
                )
            windows.user.SendMessageW(options, 0x0010, 0, 0)
            deadline = time.monotonic() + 3
            while options in windows.windows() and time.monotonic() < deadline:
                time.sleep(0.05)
            if options in windows.windows():
                raise RuntimeError("Verified terminal render form did not close")
        elif restore_format:
            reopen_for_format_restore = True
    verify_wav_format(details, wav_format)
    # Release the completed render's native context before starting another
    # semantic file-dialog operation. Never nest the two foreground controllers.
    if reopen_for_format_restore:
        restore_closed_render_format(conn, state, path.parent)
    _publish_file(staged, path, overwrite)
    published = inspect_wav(path)
    if published != details:
        raise RuntimeError("Published WAV does not match the verified rendered output")
    details.update(
        path=str(path),
        status="rendered",
        render_scope=scope,
        render_mode=render_mode,
        render_tail=render_tail,
        staging_directory=str(staging),
        overwrite=overwrite,
        notes=[
            "Actual sample rate follows FL Audio Settings.",
            "Additional selected formats or split stems remain inside staging.",
        ],
    )
    if wav_format is not None:
        details.update(wav_format_requested=wav_format,
                       wav_format_label=WAV_FORMATS[wav_format][2],
                       wav_format_before=state["wav_format_before"],
                       wav_format_restoration=state["wav_format_restoration"])
    return details


def _open_rack_menu(windows):
    racks = windows.children(class_name="TStepSeqForm", title="Channel rack")
    if len(racks) != 1:
        raise RuntimeError("Keep one unobstructed Channel Rack visible")
    captions = windows.children(racks[0], class_name="TNewCaption", title="Channel rack")
    if len(captions) != 1:
        raise RuntimeError("Cannot identify the Channel Rack menu caption")
    left, top, right, bottom = windows.rect(captions[0])
    if right - left < 80 or not 12 <= bottom - top <= 80:
        raise RuntimeError("Unexpected Channel Rack caption geometry")
    point = (left + 10, (top + bottom) / 2)
    windows._check_point(captions[0], point)
    windows.click(point)


def _sample_menu_action(windows, label, *, hover=False):
    # EnumWindows yields the active nested popup before its parent. Repeated
    # folder/plugin names (Sampler > Sampler) must resolve in that order.
    for menu in windows.windows(class_name="TQuickPopupMenuWindow"):
        point = None
        for text in (label, label + " >"):
            try:
                point = windows.find_text(menu, text)
                break
            except RuntimeError:
                windows.require_foreground()
                continue
        if point is None:
            continue
        windows._check_point(menu, point)
        if hover:
            windows.require_foreground()
            windows.mouse.position = point
            windows.require_foreground()
            time.sleep(0.2)
        else:
            windows.click(point)
        return True
    return False


def _open_sample_channel_menu(conn, windows, index, before_channels, type_id, initial_name):
    checked = conn.send_command(
        "projectFiles.focusChannel",
        {
            "index": index,
            "channel_type": type_id,
            "before_channels": before_channels,
        },
    )
    if not checked.get("success") or checked.get("channel", {}).get("name") != initial_name:
        raise RuntimeError("Sample-channel identity changed before its context menu")
    _wait_focus(conn, "rack", time.monotonic() + 3)
    racks = windows.children(class_name="TStepSeqForm", title="Channel rack")
    if len(racks) != 1:
        raise RuntimeError("Keep one unobstructed Channel Rack visible")
    if any(record["name"].casefold() == initial_name.casefold() for record in before_channels):
        raise RuntimeError("The new sample channel label is ambiguous; rename existing duplicates")
    from fl_studio_mcp.utils.arrangement_windows import _scan

    bars = windows.children(racks[0], class_name="TNumBar")
    if len(bars) != 1:
        raise RuntimeError("Keep the Channel Rack horizontal scrollbar visible")
    left, top, right, bottom = windows.rect(racks[0])
    names = (left + 100, top + 30, windows.rect(bars[0])[0] - 12, bottom - 30)
    matches = [
        record
        for record in _scan(windows, racks[0], names)
        if " ".join(record["text"].casefold().split()) == " ".join(initial_name.casefold().split())
    ]
    if len(matches) != 1:
        raise RuntimeError("Cannot read the new channel's complete name button uniquely")
    left, top, right, bottom = matches[0]["rect"]
    point = ((left + right) / 2, (top + bottom) / 2)
    windows._check_point(racks[0], point)
    windows.click(point, button="right")


def _choose_load_sample(windows, timeout=4):
    from fl_studio_mcp.utils.arrangement_windows import _scan

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        matches = []
        for menu in windows.windows(class_name="TQuickPopupMenuWindow"):
            try:
                records = _scan(windows, menu)
            except RuntimeError:
                windows.require_foreground()
                if menu not in windows.windows(class_name="TQuickPopupMenuWindow"):
                    continue
                raise
            for record in records:
                if re.fullmatch(
                    r"[li1]-?oad\s+sample[.\u2026\u201e,\s]*", record["text"].casefold()
                ):
                    left, top, right, bottom = record["rect"]
                    matches.append((menu, ((left + right) / 2, (top + bottom) / 2)))
        if len(matches) > 1:
            raise RuntimeError("Ambiguous Load sample menu action")
        if matches:
            windows._check_point(*matches[0])
            windows.click(matches[0][1])
            return
        time.sleep(0.1)
    raise RuntimeError("Cannot read the exact Load sample action in the channel context menu")


def create_sample_channel(
    conn, source: Path, channel_type: str, channel_name, mixer_track, timeout: float
) -> dict:
    deadline = time.monotonic() + timeout
    type_id = 0 if channel_type == "sampler" else 4
    with FLWindows() as windows:
        response = conn.send_command("projectFiles.prepare", {"target": "rack"})
        if not response.get("success"):
            return response
        before = response["channel_count"]
        before_channels = response["channels"]
        _wait_focus(conn, "rack", min(deadline, time.monotonic() + 5))
        _open_rack_menu(windows)
        windows.choose_menu("Add one")
        menu_steps = 0
        while time.monotonic() < deadline:
            response = conn.send_command(
                "projectFiles.inspectNewChannel",
                {
                    "before_count": before,
                    "before_channels": before_channels,
                    "channel_type": type_id,
                },
            )
            if not response.get("success"):
                return response
            if response.get("status") == "created":
                break
            if response.get("status") != "waiting":
                raise RuntimeError(
                    "Unexpected Channel Rack changes while creating sample destination"
                )
            if windows.windows(class_name="TQuickPopupMenuWindow"):
                if menu_steps >= 8:
                    raise RuntimeError("Sample plugin menu nesting exceeded the supported depth")
                selected = _sample_menu_action(windows, "Sampler" if type_id == 0 else "Audio Clip")
                if not selected and type_id == 4:
                    # Hovering a category expands it without activating a different
                    # instrument if Audio Clip is absent from the user's database.
                    selected = _sample_menu_action(windows, "Misc", hover=True)
                if selected:
                    menu_steps += 1
            time.sleep(0.1)
        else:
            raise TimeoutError("New sample destination was not created")
        index = response["channel"]["index"]
        initial_name = response["channel"]["name"]
        if initial_name.casefold() == source.stem.casefold():
            raise RuntimeError(
                "Sample filename matches the empty destination label; "
                "rename the source file before importing"
            )
        response = conn.send_command(
            "projectFiles.focusChannel",
            {"index": index, "channel_type": type_id, "before_channels": before_channels},
        )
        if not response.get("success"):
            return response
        _wait_focus(conn, "rack", min(deadline, time.monotonic() + 5))
        existing = set(windows.windows())
        _open_sample_channel_menu(conn, windows, index, before_channels, type_id, initial_name)
        _choose_load_sample(windows)
        dialog = _file_dialog(windows, existing, min(deadline, time.monotonic() + 8))
        _submit_filename(windows, dialog, source, "Open")
        while time.monotonic() < deadline:
            if dialog in windows.windows():
                time.sleep(0.1)
                continue
            response = conn.send_command(
                "projectFiles.finishImport",
                {
                    "index": index,
                    "before_count": before,
                    "channel_type": type_id,
                    "expected_stem": source.stem,
                    "initial_name": initial_name,
                    "before_channels": before_channels,
                    "mixer_track": mixer_track,
                    "channel_name": channel_name,
                },
            )
            if not response.get("success") or response.get("status") == "imported":
                response["source_path"] = str(source)
                return response
            time.sleep(0.1)
    raise TimeoutError("Sample loading was not verified; inspect the newly created channel")


def _wait_focus(conn, target, deadline):
    key = "playlist_focused" if target == "playlist" else "rack_focused"
    stable_since = None
    while time.monotonic() < deadline:
        response = conn.send_command("projectFiles.status")
        if not response.get("success"):
            raise RuntimeError(response.get("error", "FL status unavailable"))
        if response.get(key):
            if stable_since is None:
                stable_since = time.monotonic()
            elif time.monotonic() - stable_since >= 0.2:
                return response
        else:
            stable_since = None
        time.sleep(0.05)
    raise RuntimeError("FL Studio did not focus the requested file-operation context")


def prepare_playlist(conn, stop_playback=False):
    with FLWindows():
        response = conn.send_command(
            "projectFiles.prepare", {"target": "playlist", "stop_playback": stop_playback}
        )
        if not response.get("success"):
            raise RuntimeError(response.get("error", "Playlist preparation failed"))
        return _wait_focus(conn, "playlist", time.monotonic() + 5)
