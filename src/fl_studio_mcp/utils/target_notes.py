"""Fresh, target-bound Piano Roll requests through the existing native bridge."""

from __future__ import annotations

import json
import time
import uuid

from fl_studio_mcp.utils.fl_paths import get_user_data_dir
from fl_studio_mcp.utils.windows_ui import FLWindows


def _command(connection, action, params=None):
    result = connection.send_command(action, params)
    if not result.get("success") or result.get("error"):
        raise RuntimeError(result.get("error", "FL rejected " + action))
    return result


def _wait_response(response_path, request_id, target):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            response = json.loads(response_path.read_text())
            if response.get("request_id") == request_id:
                if response.get("status") != "success":
                    raise RuntimeError(response.get("message", "Guarded script failed"))
                if response.get("target") != target or response.get("protocol") != 3:
                    raise RuntimeError("Piano Roll response identity mismatch")
                return {"success": True,
                        "verification": "fresh_correlated_host_callback", **response}
        except (OSError, json.JSONDecodeError):
            pass
        time.sleep(0.05)
    raise TimeoutError("Guarded script completion unverified; preserve queue and inspect")


def _issue_guard(connection, windows, target, request_id, expires_at):
    pattern = _command(connection, "arrangement.getPattern", {"index": target["pattern_index"]})
    selected = _command(connection, "channels.getSelected")
    if (not pattern["pattern"]["active"] or pattern["pattern"]["name"] != target["pattern_name"]
            or selected["channel"]["index"] != target["channel_index"]
            or selected["channel"]["name"] != target["channel_name"]):
        raise RuntimeError("Live MIDI target changed immediately before the Piano Roll callback")
    guard = {"request_id": request_id, "target": target, "pid": windows.process_id,
             "expires_at": expires_at, "last_midi_request_id": selected["request_id"],
             "verification": "exclusive_owner_midi_and_native_caption"}
    path = get_user_data_dir() / "Settings" / "Piano roll scripts" / "mcp_target_guard.json"
    path.write_text(json.dumps(guard), encoding="utf-8")


def _piano_forms(windows):
    forms = []
    for class_name in ("TPianoRollForm", "TEventEditForm"):
        forms.extend(windows.children(class_name=class_name))
        forms.extend(windows.windows(class_name=class_name))
    return [h for h in dict.fromkeys(forms) if windows.text(h).startswith("Piano roll -")]


def _piano_caption(windows, form, channel_name):
    from fl_studio_mcp.utils.arrangement_windows import _scan

    captions = windows.children(form, class_name="TNewCaption")
    if len(captions) != 1 or not windows.text(captions[0]).startswith("Piano roll -"):
        raise RuntimeError("Expected one Piano Roll caption")
    # FL's native caption text omits the custom-drawn channel selector.
    left, top, right, bottom = windows.rect(form)
    records = _scan(windows, form, (left, top, right, min(bottom, top + 62)))
    def normal(value):
        return "".join(c for c in value.casefold() if c.isalnum())
    text = " ".join(r["text"] for r in records)
    expected = normal(channel_name)
    candidates = {normal(r["text"]) for r in records}
    for record in records:
        words = record.get("words", [])
        for start in range(len(words)):
            for end in range(start + 1, min(len(words) + 1, start + 12)):
                value = normal(" ".join(w["text"] for w in words[start:end]))
                if value != expected:
                    continue
                # Do not accept Sampler from Sampler #2 / Pad from Pad 1.
                if end < len(words):
                    suffix = words[end]["text"].lstrip("#")
                    gap = words[end]["rect"][0] - words[end - 1]["rect"][2]
                    if suffix.isdigit() and gap < 16:
                        continue
                candidates.add(value)
    if not candidates.intersection((expected, "pianoroll" + expected)):
        raise RuntimeError("Piano Roll channel selector did not match: " + text)
    return captions[0]


def _launch_named_script(windows, channel_name):
    forms = _piano_forms(windows)
    if len(forms) != 1:
        raise RuntimeError("Expected one visible Piano Roll after selecting the target")
    caption = _piano_caption(windows, forms[0], channel_name)
    left, top, right, bottom = windows.rect(caption)
    point = (left + 10, (top + bottom) / 2)
    windows._check_point(caption, point)
    windows.click(point)
    windows.choose_menu("Tools")
    windows.choose_menu("ComposeWithLLM")


def target_notes(connection, target, notes=None, expected_notes_sha256=None):
    """One correlated operation with MIDI/caption identity and callback score guards."""
    scripts = get_user_data_dir() / "Settings" / "Piano roll scripts"
    request_path, response_path = scripts / "mcp_request.json", scripts / "mcp_response.json"
    if request_path.exists() and json.loads(request_path.read_text()) not in ([], {}):
        raise RuntimeError("Existing Piano Roll queue is not empty; preserved without triggering")
    capabilities = _command(connection, "system.getCapabilities")
    transport = _command(connection, "transport.getStatus")
    if (not capabilities.get("safe_to_edit") or capabilities.get("popup_open")
            or transport["is_playing"] or transport["is_recording"]):
        raise RuntimeError("FL must be editable with transport stopped")
    pattern = _command(connection, "arrangement.getPattern", {"index": target["pattern_index"]})
    channel = _command(connection, "channels.getInfo", {"index": target["channel_index"]})
    if (pattern["pattern"]["name"] != target["pattern_name"]
            or channel["name"] != target["channel_name"]):
        raise ValueError("Expected target name differs from the live pattern/channel")
    all_channels = _command(connection, "channels.getAll")["channels"]
    if sum(c["name"] == target["channel_name"] for c in all_channels) != 1:
        raise ValueError("Target channel name is ambiguous; no Piano Roll operation started")
    active = _command(connection, "arrangement.getPatterns")["active_pattern"]
    selected = _command(connection, "channels.getSelected")["channel"]
    request_id = uuid.uuid4().hex
    request = {"protocol": 3, "request_id": request_id, "expires_at": time.time() + 20,
               "target": target,
               "action": "read_target_notes" if notes is None else "replace_target_notes"}
    if notes is not None:
        request.update(notes=notes, expected_notes_sha256=expected_notes_sha256)
    started = False
    try:
        _command(connection, "arrangement.selectPattern", {"index": target["pattern_index"]})
        _command(connection, "channels.selectOne", {"index": target["channel_index"]})
        with FLWindows() as windows:
            from fl_studio_mcp.utils.project_files_windows import _wait_focus

            _command(connection, "projectFiles.prepare", {"target": "rack"})
            _wait_focus(connection, "rack", time.monotonic() + 3)
            windows.press("f7")
            time.sleep(0.3)
            # De-select only notes in the identified target Piano Roll before launching.
            forms = _piano_forms(windows)
            if len(forms) != 1:
                owned = windows.windows() + windows.children()
                evidence = [(windows.class_name(h), windows.text(h)) for h in owned
                            if "piano" in windows.text(h).casefold()]
                raise RuntimeError("Target Piano Roll not visible: " + repr(evidence))
            _piano_caption(windows, forms[0], target["channel_name"])
            windows.press("ctrl+d")
            temporary = request_path.with_suffix(".tmp")
            temporary.write_text(json.dumps(request), encoding="utf-8")
            temporary.replace(request_path)
            response_path.unlink(missing_ok=True)
            _issue_guard(connection, windows, target, request_id, request["expires_at"])
            started = True
            _launch_named_script(windows, target["channel_name"])
            result = _wait_response(response_path, request_id, target)
            actual_pattern = _command(connection, "arrangement.getPattern", {
                "index": target["pattern_index"]
            })["pattern"]
            actual_channel = _command(connection, "channels.getSelected")["channel"]
            if (not actual_pattern["active"] or actual_channel["index"] != target["channel_index"]):
                raise RuntimeError("Live target changed after callback; inspect before any retry")
            result["target_verification"] = "exclusive_owner_midi_and_native_caption"
            result["project_changed_after"] = _command(
                connection, "system.getProjectSummary"
            )["changed"]
            return result
    except (OSError, ValueError, RuntimeError, TimeoutError) as exc:
        return {"success": False, "status": "unknown" if started else "rejected",
                "error": str(exc), "request_id": request_id, "queue_preserved": started}
    finally:
        # Selectors only; never undo notes by reloading a project.
        _command(connection, "arrangement.selectPattern", {"index": active})
        if selected is not None:
            _command(connection, "channels.selectOne", {"index": selected["index"]})
