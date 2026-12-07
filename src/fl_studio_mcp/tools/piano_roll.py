"""Piano Roll tools for FL Studio - persistent note placement.

This module provides tools for creating, editing, and deleting notes in
FL Studio's piano roll. Unlike MIDI real-time note triggering, these
tools create persistent notes by communicating with FL Studio's Piano Roll
scripting API via JSON files.

Communication flow:
1. MCP server writes requests to mcp_request.json
2. Keystroke trigger (Cmd+Opt+Y) executes FL Studio's ComposeWithLLM script
3. Script reads JSON, modifies piano roll, exports state to piano_roll_state.json
"""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from fl_studio_mcp.utils.fl_paths import get_user_data_dir
from fl_studio_mcp.utils.fl_trigger import get_trigger, trigger_fl_studio
from fl_studio_mcp.utils.midi_connection import _mailbox_lock

if TYPE_CHECKING:
    from fastmcp import FastMCP


_SCRIPT_WAIT_TIMEOUT = 10.0
_pending_script = None


def _get_fl_scripts_dir() -> Path:
    """Get the FL Studio Piano Roll scripts directory."""
    scripts_dir = get_user_data_dir() / "Settings" / "Piano roll scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)
    return scripts_dir


def _get_request_file() -> Path:
    """Get the path to the MCP request JSON file."""
    return _get_fl_scripts_dir() / "mcp_request.json"


def _get_response_file() -> Path:
    """Get the path to the MCP response JSON file."""
    return _get_fl_scripts_dir() / "mcp_response.json"


def _get_state_file() -> Path:
    """Get the path to the piano roll state JSON file."""
    return _get_fl_scripts_dir() / "piano_roll_state.json"


def _await_pending_script(allow_failed: bool = False) -> None:
    """Keep a timed-out script's queue protected until its real completion arrives."""
    global _pending_script
    if _pending_script is None:
        return
    deadline = time.monotonic() + _SCRIPT_WAIT_TIMEOUT
    while True:
        try:
            result = json.loads(_pending_script['response'].read_text())
            if (not isinstance(result, dict) or result.get("protocol") == 3
                    or result.get("batch_id", _pending_script["batch_id"])
                    != _pending_script["batch_id"]):
                result = {}
            if result.get('status') == 'error':
                if allow_failed:
                    _pending_script = None
                    return
                raise RuntimeError(
                    'The previous Piano Roll script failed; its queue is preserved. '
                    'Inspect the project and use fl_clear_request_queue before retrying. '
                    + str(result.get('message', ''))
                )
            if (result.get('status') == 'success'
                    and result.get('requests_processed') == _pending_script['count']
                    and json.loads(_pending_script['request'].read_text()) == []):
                _pending_script = None
                return
        except (OSError, ValueError):
            pass  # FL writes JSON in place; wait for both complete records.
        if time.monotonic() >= deadline:
            raise RuntimeError(
                'Piano Roll script completion is unverified; the queue is preserved. '
                'Further queue changes are blocked until its response arrives. '
                'Inspect FL Studio before retrying or triggering the script manually.'
            )
        time.sleep(.05)


def _trigger_and_wait() -> None:
    """Verify consumption of this queue instead of relying on the hotkey delay."""
    global _pending_script
    _await_pending_script()
    request_file = _get_request_file()
    requests = _read_queue(request_file) or [{"action": "refresh"}]
    batch_id = uuid.uuid4().hex
    requests[0]["_mcp_batch_id"] = batch_id
    response_file = _get_response_file()
    response_file.unlink(missing_ok=True)
    _write_queue(request_file, requests)
    _pending_script = {
        "request": request_file, "response": response_file,
        "count": len(requests), "batch_id": batch_id,
    }
    # A failed send can still have reached FL before the focus guard reported failure.
    trigger_fl_studio()
    _await_pending_script()


def _read_queue(path: Path) -> list:
    if not path.exists():
        return []
    try:
        content = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError("Cannot read the preserved Piano Roll request queue") from exc
    if content == {}:
        return []
    if isinstance(content, dict) and content.get("protocol") != 3 and content.get("action"):
        return [content]
    if isinstance(content, list) and all(isinstance(item, dict) for item in content):
        return content
    raise RuntimeError("Piano Roll queue contains an invalid or guarded request and was preserved")


def _write_queue(path: Path, requests: list) -> None:
    temporary = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text(json.dumps(requests, indent=2), encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _write_request(request: dict | list) -> None:
    """Write a request to the MCP request file."""

    with _mailbox_lock:
        _await_pending_script()
        request_file = _get_request_file()

        existing = _read_queue(request_file)

        # Append new request(s)
        if isinstance(request, list):
            existing.extend(request)
        else:
            existing.append(request)

        _write_queue(request_file, existing)


def _clear_request_file() -> None:
    """Clear the request file."""

    with _mailbox_lock:
        _await_pending_script(allow_failed=True)
        request_file = _get_request_file()
        if request_file.exists():
            request_file.unlink()


def _read_state() -> dict | None:
    """Read the current piano roll state."""
    state_file = _get_state_file()
    if not state_file.exists():
        return None

    try:
        with open(state_file) as f:
            return json.load(f)
    except (json.JSONDecodeError, IOError):
        return None


def _midi_to_note_name(midi: int) -> str:
    """Convert MIDI note number to note name."""
    note_names = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
    note_name = note_names[midi % 12]
    octave = (midi // 12) - 1
    return f"{note_name}{octave}"


def _get_trigger_info(auto_trigger: bool) -> str:
    """Attempt to trigger FL Studio and return a status suffix string."""
    if not auto_trigger:
        return ""
    trigger = get_trigger()
    if not trigger.is_supported:
        return f" Auto-trigger not supported on {trigger.platform}. Press the trigger key manually."
    try:
        _trigger_and_wait()
    except RuntimeError as exc:
        return f" Warning: {exc}"
    return " FL Studio processed the queued requests."


def _queue_request(request: dict | list, auto_trigger: bool) -> str:
    """Keep queue mutation and its script execution in one native transaction."""
    with _mailbox_lock:
        _write_request(request)
        return _get_trigger_info(auto_trigger)


def register_piano_roll_tools(mcp: FastMCP) -> None:
    @mcp.tool()
    def fl_inspect_piano_bridge_state() -> dict:
        """Read only this bridge's queue identity and FL's Piano Roll script menus."""
        from fl_studio_mcp.utils.arrangement_windows import _scan
        from fl_studio_mcp.utils.target_notes import _piano_forms
        from fl_studio_mcp.utils.windows_ui import FLWindows

        with _mailbox_lock:
            with FLWindows(activate=False) as windows:
                queue = _get_request_file()
                request = json.loads(queue.read_text()) if queue.exists() else []
                return {"success": True, "pid": windows.process_id,
                        "project_window_title": windows.text(windows.root),
                        "queue": request,
                        "piano_forms": [{"hwnd": h, "title": windows.text(h)}
                                        for h in _piano_forms(windows)],
                        "script_menus": [{"hwnd": h, "records": _scan(windows, h)}
                                         for h in windows.windows(
                                             class_name="TQuickPopupMenuWindow")]}

    @mcp.tool()
    def fl_get_target_notes(
        pattern_index: int, channel_index: int, expected_pattern: str, expected_channel: str
    ) -> dict:
        """Fresh full score with MIDI/caption target identity and callback score guard.

        Opens only the identified Piano Roll and runs the exact ComposeWithLLM
        script by name, not an unverified last-script shortcut. Requires upgraded
        installed bridge. Returns native integer ticks and full note properties,
        plus notes_sha256 for guarded replacement. Target selectors are restored;
        note selection is cleared. Never reads the old cached state file.
        FL26 Piano Roll Python lacks MIDI modules: target identity is observed via
        MIDI and the unique owned caption before/after, with a PID/request/epoch
        receipt checked inside the callback. Requires exclusive foreground ownership.
        """
        from fl_studio_mcp.utils.connection import get_connection
        from fl_studio_mcp.utils.target_notes import target_notes

        connection = get_connection()
        with connection.transaction():
            return target_notes(connection, {
                "pattern_index": pattern_index, "pattern_name": expected_pattern,
                "channel_index": channel_index, "channel_name": expected_channel,
            })

    @mcp.tool()
    def fl_replace_target_notes(
        pattern_index: int, channel_index: int, expected_pattern: str, expected_channel: str,
        expected_notes_sha256: str, notes: list[dict],
    ) -> dict:
        """Replace one identified score after a fresh read and compare-and-swap guard.

        notes use native properties: number (MIDI), time/length (integer ticks),
        velocity/pan (0..1), and optional properties returned by fl_get_target_notes.
        All other pattern/channel scores remain outside the operation. The host
        callback checks the target receipt/PID/MIDI epoch/expiry and score hash
        before deletion, validates all detached notes first, and restores originals
        if adding fails. MIDI/caption target checks require one exclusive operator;
        this is not an independent pattern/channel getter inside Piano Roll Python.
        """
        from fl_studio_mcp.utils.connection import get_connection
        from fl_studio_mcp.utils.target_notes import target_notes

        connection = get_connection()
        with connection.transaction():
            return target_notes(connection, {
                "pattern_index": pattern_index, "pattern_name": expected_pattern,
                "channel_index": channel_index, "channel_name": expected_channel,
            }, notes, expected_notes_sha256)

    """Register piano roll tools with the MCP server."""

    @mcp.tool()
    def fl_send_notes(
        notes: list[dict],
        mode: str = "add",
        auto_trigger: bool = True
    ) -> str:
        """Add or replace notes in the FL Studio piano roll.

        This creates persistent notes in the currently open piano roll pattern.
        Notes use quarter-note timing for simplicity.

        Args:
            notes: List of note objects with properties:
                   - midi (int): MIDI note number (60 = C4/Middle C)
                   - duration (float): Length in quarter notes (1.0 = quarter note)
                   - time (float, optional): Start position in quarter notes (default 0)
                   - velocity (float, optional): Velocity 0.0-1.0 (default 0.8)
            mode: "add" to add notes, "replace" to clear existing notes first
            auto_trigger: Whether to automatically trigger FL Studio (default True)

        Example notes:
            [
                {"midi": 60, "duration": 1.0, "time": 0},      # C4 quarter note at beat 0
                {"midi": 64, "duration": 1.0, "time": 0},      # E4 (chord with C4)
                {"midi": 67, "duration": 1.0, "time": 0},      # G4 (C major chord)
                {"midi": 60, "duration": 0.5, "time": 1.0},    # C4 eighth note at beat 1
            ]
        """
        if not notes:
            return "Error: No notes provided"

        # Validate notes
        for i, note in enumerate(notes):
            if "midi" not in note:
                return f"Error: Note {i} missing 'midi' field"
            if "duration" not in note:
                return f"Error: Note {i} missing 'duration' field"

            # Set defaults
            note.setdefault("time", 0)
            note.setdefault("velocity", 0.8)

        requests = []

        # If replace mode, clear first
        if mode == "replace":
            requests.append({"action": "clear"})

        # Add notes request
        requests.append({
            "action": "add_notes",
            "notes": notes
        })

        trigger_info = _queue_request(requests, auto_trigger)
        note_count = len(notes)
        note_summary = ", ".join(
            f"{_midi_to_note_name(n['midi'])}@{n.get('time', 0)}"
            for n in notes[:5]
        )
        if note_count > 5:
            note_summary += f", ... ({note_count - 5} more)"

        return f"Queued {note_count} note(s): {note_summary}.{trigger_info}"

    @mcp.tool()
    def fl_send_chord(
        midi_notes: list[int],
        time: float = 0,
        duration: float = 1.0,
        velocity: float = 0.8,
        auto_trigger: bool = True
    ) -> str:
        """Add a chord (multiple simultaneous notes) to the FL Studio piano roll.

        This is a convenience function for adding multiple notes at the same time
        with the same duration. For more control, use fl_send_notes.

        Args:
            midi_notes: List of MIDI note numbers (e.g., [60, 64, 67] for C major)
            time: Start position in quarter notes (default 0)
            duration: Length in quarter notes for all notes (default 1.0)
            velocity: Velocity 0.0-1.0 for all notes (default 0.8)
            auto_trigger: Whether to automatically trigger FL Studio

        Example - C major chord at beat 0:
            fl_send_chord([60, 64, 67], time=0, duration=1.0)

        Example - Am7 chord at beat 2:
            fl_send_chord([57, 60, 64, 67], time=2, duration=2.0)
        """
        if not midi_notes:
            return "Error: No MIDI notes provided"

        # Build chord notes with velocity included
        chord_notes = [
            {"midi": midi, "velocity": velocity}
            for midi in midi_notes
        ]

        request = {
            "action": "add_chord",
            "time": time,
            "duration": duration,
            "notes": chord_notes
        }

        trigger_info = _queue_request(request, auto_trigger)
        note_names = ", ".join(_midi_to_note_name(n) for n in midi_notes)
        return f"Queued chord [{note_names}] at beat {time}, duration {duration}.{trigger_info}"

    @mcp.tool()
    def fl_delete_notes(
        notes: list[dict],
        auto_trigger: bool = True
    ) -> str:
        """Delete specific notes from the FL Studio piano roll.

        Args:
            notes: List of notes to delete, matching by midi and time:
                   - midi (int): MIDI note number
                   - time (float): Start position in quarter notes
            auto_trigger: Whether to automatically trigger FL Studio

        Example:
            [{"midi": 60, "time": 0}, {"midi": 64, "time": 0}]
        """
        if not notes:
            return "Error: No notes specified for deletion"

        request = {
            "action": "delete_notes",
            "notes": notes
        }
        trigger_info = _queue_request(request, auto_trigger)
        return f"Queued deletion of {len(notes)} note(s).{trigger_info}"

    @mcp.tool()
    def fl_clear_piano_roll(auto_trigger: bool = True) -> str:
        """Clear all notes from the FL Studio piano roll.

        Args:
            auto_trigger: Whether to automatically trigger FL Studio
        """
        request = {"action": "clear"}
        trigger_info = _queue_request(request, auto_trigger)
        return f"Queued clear all notes.{trigger_info}"

    @mcp.tool()
    def fl_get_piano_roll_state() -> dict:
        """Get the current state of notes in the FL Studio piano roll.

        Returns a dictionary containing:
        - ppq: Pulses per quarter note (ticks per beat)
        - notes: List of all notes with their properties

        Note: This reads from the last exported state. Trigger FL Studio
        (Cmd+Opt+Y on macOS) to refresh the state file after making changes.
        """
        state = _read_state()

        if state is None:
            return {
                "error": "No piano roll state available. Make sure FL Studio's "
                         "ComposeWithLLM script has been run at least once."
            }

        # Add human-readable note names
        if "notes" in state:
            for note in state["notes"]:
                if "midi" in note:
                    note["note_name"] = _midi_to_note_name(note["midi"])

        return state

    @mcp.tool()
    def fl_clear_request_queue() -> str:
        """Clear any pending note requests without executing them.

        Use this if you want to cancel queued changes before triggering FL Studio.
        """
        _clear_request_file()
        return "Request queue cleared."

    @mcp.tool()
    def fl_trigger_script() -> str:
        """Manually trigger FL Studio to process pending note requests.

        This sends the keystroke (Cmd+Opt+Y on macOS, Ctrl+Alt+Y on Windows)
        to FL Studio to execute the ComposeWithLLM piano roll script.
        """
        trigger = get_trigger()

        if not trigger.is_supported:
            return f"Error: Auto-trigger not supported on {trigger.platform}"

        with _mailbox_lock:
            try:
                _trigger_and_wait()
            except RuntimeError as exc:
                return f"Script completion unverified: {exc}"

        return "FL Studio confirmed the Piano Roll script completed."

    @mcp.tool()
    def fl_get_piano_roll_info() -> dict:
        """Get information about the Piano Roll integration status.

        Returns platform info, file paths, and whether auto-triggering is supported.
        """
        trigger = get_trigger()

        return {
            "platform": trigger.platform,
            "auto_trigger_supported": trigger.is_supported,
            "trigger_keystroke": trigger.keystroke,
            "scripts_dir": str(_get_fl_scripts_dir()),
            "request_file": str(_get_request_file()),
            "state_file": str(_get_state_file()),
            "request_file_exists": _get_request_file().exists(),
            "state_file_exists": _get_state_file().exists(),
        }
