"""Guard cleanup against native Delete's index compaction."""

from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from fl_studio_mcp.utils import arrangement_windows as native


def exercise(monkeypatch, wrong_name=False, shifted=True):
    original = {"index": 12, "name": "Pattern 12", "is_default": False,
                "length_steps": 128, "color": 3}
    moved = dict(original, index=13, name="Pattern 13" if shifted else "Wrong")
    calls = []
    scans = [{"words": [{"text": "PATTERNS", "rect": (1, 1, 3, 3)}]}]
    window = SimpleNamespace(root=1, rect=lambda _: (0, 0, 1000, 800),
                             click=lambda point: calls.append(point),
                             choose_menu=lambda name: calls.append(name))
    monkeypatch.setattr(native, "FLWindows", lambda: nullcontext(window))
    monkeypatch.setattr(native, "_scan", lambda *args: scans)
    monkeypatch.setattr(native, "finish_empty_pattern_insert", lambda *args: None)
    window.process_id = 1
    window.text = lambda _: "fixture.flp - FL Studio"

    def command(connection, action, params=None):
        if action == "arrangement.getPatterns":
            return {"patterns": [moved if calls else original]}
        if action == "arrangement.selectPattern":
            return {"pattern": original}
        return {"pattern": {"is_default": True}}

    monkeypatch.setattr(native, "_command", command)
    return calls, lambda: native.insert_empty_pattern_before(
        None, 12, "Wrong" if wrong_name else "Pattern 12"
    )


def test_insertion_rejects_stale_identity_before_native_input(monkeypatch):
    calls, run = exercise(monkeypatch, wrong_name=True)
    with pytest.raises(ValueError, match="identity"):
        run()
    assert calls == []


def test_insertion_checks_shifted_pattern_identities(monkeypatch):
    calls, run = exercise(monkeypatch)
    assert run()["success"] is True
    assert calls[-1] == "Insert one"


def test_insertion_reports_failed_shift_without_retry(monkeypatch):
    calls, run = exercise(monkeypatch, shifted=False)
    with pytest.raises(RuntimeError, match="shift verification"):
        run()
    assert calls.count("Insert one") == 1


@pytest.mark.parametrize("failure", [None, "pid", "title", "typed_text", "other_form", "playing"])
def test_finish_insert_closes_only_empty_owned_naming_form(monkeypatch, failure):
    visible = [2] if failure != "other_form" else [2, 3]
    sent = []

    def send(hwnd, msg, wp, lp):
        sent.append((hwnd, msg))
        visible.remove(hwnd)

    window = SimpleNamespace(
        root=1, process_id=77 if failure != "pid" else 88,
        text=lambda h: ("fixture.flp" if failure != "title" else "other.flp") if h == 1
        else ("Pattern 12 name" if h == 2 else ("typed" if failure == "typed_text" else "")),
        windows=lambda: list(visible), class_name=lambda h: "TNameEditForm",
        children=lambda *a, **kw: [4], user=SimpleNamespace(SendMessageW=send),
    )
    monkeypatch.setattr(native, "FLWindows", lambda **kw: nullcontext(window))

    def command(connection, action, params=None):
        if action == "transport.getStatus":
            return {"is_playing": failure == "playing", "is_recording": False}
        if action == "arrangement.getPattern":
            return {"pattern": {"is_default": True, "active": True}}
        return {"safe_to_edit": True, "popup_open": False}

    monkeypatch.setattr(native, "_command", command)
    if failure:
        with pytest.raises(RuntimeError):
            native.finish_empty_pattern_insert(None, 12, 77, "fixture.flp")
        assert sent == []
    else:
        assert native.finish_empty_pattern_insert(None, 12, 77, "fixture.flp")["success"]
        assert sent == [(2, 0x0010)]
