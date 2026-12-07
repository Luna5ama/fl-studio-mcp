"""Host-side guards must reject stale/mistargeted writes before deleting notes."""

import copy
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest


class Note:
    def __init__(self, number=60):
        self.number, self.time, self.length = number, 0, 96
        self.velocity, self.pan = 0.75, 0.5

    def clone(self):
        return copy.copy(self)


@pytest.fixture
def host(monkeypatch):
    notes = [Note()]
    deleted = []
    score = SimpleNamespace(PPQ=96, getNote=lambda i: notes[i])

    class Score:
        PPQ = 96

        @property
        def noteCount(self):
            return len(notes)

        def getNote(self, index):
            return notes[index]

        def addNote(self, note):
            notes.append(note)

        def deleteNote(self, index):
            deleted.append(index)
            del notes[index]

    score = Score()
    monkeypatch.setitem(sys.modules, "flpianoroll", SimpleNamespace(score=score, Note=Note))
    monkeypatch.setitem(sys.modules, "channels", SimpleNamespace(
        channelNumber=lambda global_index: 9, getChannelName=lambda *args: "Kick"))
    monkeypatch.setitem(sys.modules, "patterns", SimpleNamespace(
        patternNumber=lambda: 2, getPatternName=lambda index: "Kick pattern"))
    monkeypatch.setitem(sys.modules, "general", SimpleNamespace(getChangedFlag=lambda: 0))
    monkeypatch.setitem(sys.modules, "transport", SimpleNamespace(
        isPlaying=lambda: False, isRecording=lambda: False))
    script = Path(__file__).resolve().parents[1] / "scripts" / "ComposeWithLLM.pyscript"
    namespace = {}
    exec(compile(script.read_text(), str(script), "exec"), namespace)
    request = {"request_id": "test", "expires_at": time.time() + 10,
               "action": "read_target_notes", "target": {
                   "pattern_index": 2, "pattern_name": "Kick pattern",
                   "channel_index": 9, "channel_name": "Kick"}}
    return namespace, notes, deleted, request, score


def test_fresh_read_has_current_target_and_hash(host):
    namespace, notes, deleted, request, _ = host
    result = namespace["process_guarded_request"](request)
    assert result["status"] == "success" and len(result["notes"]) == 1
    assert result["target"] == request["target"] and len(result["notes_sha256"]) == 64
    assert not deleted


@pytest.mark.parametrize("failure", ["expired", "wrong_target", "stale_hash", "invalid_note"])
def test_rejected_write_never_deletes_existing_notes(host, failure):
    namespace, notes, deleted, request, _ = host
    read = namespace["process_guarded_request"](request)
    request.update(action="replace_target_notes", expected_notes_sha256=read["notes_sha256"],
                   notes=[{"number": 61, "time": 0, "length": 96}])
    if failure == "expired":
        request["expires_at"] = 0
    elif failure == "wrong_target":
        request["target"]["channel_index"] = 8
    elif failure == "stale_hash":
        request["expected_notes_sha256"] = "bad"
    else:
        request["notes"].append({"number": 999, "time": 0, "length": 96})
    result = namespace["process_guarded_request"](request)
    assert result["status"] == "error" and notes[0].number == 60 and not deleted


def test_add_failure_rolls_back_original_notes(host):
    namespace, notes, deleted, request, score = host
    read = namespace["process_guarded_request"](request)
    request.update(action="replace_target_notes", expected_notes_sha256=read["notes_sha256"],
                   notes=[{"number": 61, "time": 0, "length": 96}])

    def add(note):
        if note.number == 61:
            raise RuntimeError("Host rejected new note")
        notes.append(note)

    score.addNote = add
    result = namespace["process_guarded_request"](request)
    assert result["status"] == "error" and len(notes) == 1 and notes[0].number == 60


@pytest.mark.parametrize("matching_receipt", [True, False])
def test_piano_context_without_midi_modules_requires_bound_receipt(
    host, monkeypatch, tmp_path, matching_receipt
):
    namespace, notes, deleted, request, _ = host
    monkeypatch.setitem(sys.modules, "channels", None)
    namespace["USER_DATA_DIR"] = str(tmp_path)
    scripts = tmp_path / "Settings" / "Piano roll scripts"
    scripts.mkdir(parents=True)
    guard = {"request_id": request["request_id"], "target": request["target"],
             "pid": os.getpid(), "expires_at": request["expires_at"],
             "last_midi_request_id": "last"}
    (scripts / "mcp_target_guard.json").write_text(json.dumps(guard))
    (scripts / "mcp_midi_epoch.json").write_text(json.dumps({
        "action": "channels.getSelected", "request_id": "last" if matching_receipt else "other"
    }))
    result = namespace["process_guarded_request"](request)
    assert (result["status"] == "success") is matching_receipt
    assert not deleted and notes[0].number == 60
