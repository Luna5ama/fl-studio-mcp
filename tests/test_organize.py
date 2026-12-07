import sys
from copy import deepcopy
from itertools import permutations
from types import SimpleNamespace

import pytest

from fl_studio_mcp.tools import organize
from fl_studio_mcp.utils.organize_plan import (
    action_view,
    compile_plan,
    differences,
    predict,
    with_ids,
)


@pytest.fixture
def inventory():
    def row(i, name, **fields):
        return dict(index=i, name=name, color=0, **fields)

    return {
        "revision": "example",
        "project": {"title": "Fixture"},
        "reorder": dict.fromkeys(("channels", "patterns", "playlist", "mixer"), "a"),
        "channels": [
            row(0, "Lead", target_mixer=1), row(1, "Bass", target_mixer=2),
            row(2, "Drums", target_mixer=2),
        ],
        "patterns": [row(1, "Chorus"), row(2, "Verse"), row(3, "Intro")],
        "playlist": [row(1, "Drums"), row(2, "Track 2"), row(3, "Bass")],
        "mixer": [
            row(0, "Master", fixed="master"),
            row(1, "Lead", slots=[{"index": 0, "name": "Delay"}]),
            row(2, "Insert 2", slots=[]),
            row(3, "Current", fixed="utility"),
        ],
        "routes": [
            dict(source_track=1, destination_track=2, enabled=True, level=0, sidechain_only=True),
            dict(
                source_track=2, destination_track=0, enabled=True, level=0.7, sidechain_only=False,
            ),
        ],
    }


def test_ids_and_all_channel_permutations(inventory):
    state = with_ids(inventory)
    assert state == with_ids(inventory)
    current = [row["id"] for row in state["channels"]]
    for order in permutations(current):
        actions, final = compile_plan(state, {
            "revision": state["revision"], "channels": {"order": list(order)},
        })
        predicted = state
        for action in actions:
            predicted = predict(predicted, action)
        assert predicted == final
        assert [row["id"] for row in final["channels"]] == list(order)
        assert not differences(final, predicted)


def test_partial_playlist_permutation_and_metadata_follow_identity(inventory):
    state = with_ids(inventory)
    a, b, c = [row["id"] for row in state["playlist"]]
    actions, final = compile_plan(state, {
        "revision": state["revision"],
        "playlist": {"order": [c, a], "edits": {a: {"name": "Kick", "color": 0x123456}}},
    })
    assert [row["id"] for row in final["playlist"]] == [c, b, a]
    assert [row["name"] for row in final["playlist"]] == ["Bass", "Track 2", "Kick"]
    assert final["playlist"][2]["color"] == 0x123456
    assert len(actions) == 4
    assert actions[0]["steps"] == 2
    assert inventory["playlist"][0]["name"] == "Drums"


def test_unnamed_pattern_default_name_follows_its_new_index(inventory):
    inventory["patterns"][2]["name"] = "Pattern 3"
    state = with_ids(inventory)
    a, b, c = [row["id"] for row in state["patterns"]]
    _, final = compile_plan(state, {
        "revision": state["revision"], "patterns": {"order": [c, a, b]},
    })
    assert [row["name"] for row in final["patterns"]] == ["Pattern 1", "Chorus", "Verse"]


def test_mixer_step_remaps_destinations_routes_and_slots(inventory):
    state = with_ids(inventory)
    _, a, b, _ = [row["id"] for row in state["mixer"]]
    actions, final = compile_plan(state, {
        "revision": state["revision"], "mixer": {"order": [b, a]},
    })
    assert len(actions) == 1
    assert [row["target_mixer"] for row in final["channels"]] == [2, 1, 1]
    assert final["mixer"][1]["name"] == "Insert 1"
    assert final["mixer"][2]["slots"] == [{"index": 0, "name": "Delay"}]
    assert [(r["source_track"], r["destination_track"], r["level"]) for r in final["routes"]] == [
        (1, 0, 0.7), (2, 1, 0),
    ]
    wrong = deepcopy(final)
    wrong["channels"][0]["target_mixer"] = 1
    wrong["mixer"][2]["slots"] = []
    wrong["routes"][1]["level"] = 0.2
    assert differences(final, wrong) == ["channels", "mixer", "routes"]


def test_reversal_is_batched_and_scoped(inventory):
    inventory["channels"] = [
        dict(index=i, name=f"Row {i}", color=0, target_mixer=0) for i in range(26)
    ]
    state = with_ids(inventory)
    order = [row["id"] for row in state["channels"][:20]]
    actions, final = compile_plan(state, {
        "revision": state["revision"], "channels": {"order": order[::-1]},
    })
    assert len(actions) == 19
    assert sum(action["steps"] for action in actions) == 190
    assert [row["id"] for row in final["channels"][:20]] == order[::-1]
    view = action_view(state, actions[0])
    assert len(view["rows"]) == 20
    assert "routes" not in view and "channel_targets" not in view


def test_reorder_chooses_one_downward_move_for_rotation(inventory):
    state = with_ids(inventory)
    a, b, c = [row["id"] for row in state["patterns"]]
    actions, final = compile_plan(state, {
        "revision": state["revision"], "patterns": {"order": [b, c, a]},
    })
    assert len(actions) == 1
    assert (actions[0]["source"], actions[0]["destination"], actions[0]["steps"]) == (1, 3, 2)
    assert [row["id"] for row in final["patterns"]] == [b, c, a]


def test_mixer_waits_for_selected_track_before_issuing_next_move(monkeypatch, inventory):
    monkeypatch.setattr(organize.time, "sleep", lambda _: None)
    calls = []
    replies = iter(("waiting", "ready", "ready"))

    def command(conn, name, params):
        assert name == "stepMixer"
        calls.append((params["source"], params["advance"]))
        return {"status": next(replies)}

    monkeypatch.setattr(organize, "_command", command)
    organize._advance_mixer(
        None, {**inventory, "session": 7}, {"source": 53, "destination": 55}, float("inf"),
        organize._MoveProgress(),
    )
    assert calls == [(54, True), (54, True), (55, False)]


def test_prevalidates_revision_ids_colors_and_fixed_tracks(inventory):
    state = with_ids(inventory)
    master, first = [row["id"] for row in state["mixer"][:2]]
    configs = [
        {"revision": "stale"},
        {"channels": {"order": ["absent"]}},
        {"mixer": {"order": [first, master]}},
        {"mixer": {"edits": {first: {"color": True}}}},
        {"mixer": {"edits": {first: {"name": "bad\nname"}}}},
        {"mixer": {"order": [first, first]}},
    ]
    for config in configs:
        with pytest.raises(ValueError):
            compile_plan(state, {"revision": state["revision"], **config})


def test_dry_run_refuses_a_swap_without_any_identity_witness(inventory):
    inventory["playlist"][0]["name"] = "Track 1"
    state = with_ids(inventory)
    a, b = [row["id"] for row in state["playlist"][:2]]
    with pytest.raises(ValueError, match="indistinguishable"):
        compile_plan(state, {
            "revision": state["revision"], "playlist": {"order": [b, a]},
        })


def test_playlist_ocr_separator_does_not_remove_word_boundaries():
    assert organize._playlist_label("Drums I Clap Loop") == organize._playlist_label(
        "Drums | Clap Loop"
    )
    assert organize._playlist_label("Drums I Clap Loop") != organize._playlist_label(
        "Drums I ClapLoop"
    )


def test_playlist_moves_down_through_different_row_heights(monkeypatch, inventory):
    from fl_studio_mcp.utils import arrangement_windows

    bounds = (0, 0, 800, 600)
    window = SimpleNamespace(rect=lambda _: bounds, _check_point=lambda *_: None)
    rows = inventory["playlist"]
    records = [
        {"text": row["name"], "rect": (80, y, 140, y + 10)}
        for row, y in zip(rows, (70, 100, 140))
    ]
    grid = SimpleNamespace(
        ruler_y=40, canvas_left=250, canvas_boundary_source="playlist_horizontal_scroller",
    )
    monkeypatch.setattr(arrangement_windows, "_playlist", lambda _: 1)
    monkeypatch.setattr(arrangement_windows, "_scan", lambda *_, **kwargs: records)
    monkeypatch.setattr(arrangement_windows, "_calibrate", lambda *_, **kwargs: grid)
    monkeypatch.setattr(arrangement_windows, "_native_canvas_boundary", lambda *_: grid)
    action = {"source": 1, "destination": 3}
    assert organize._locate_playlist(window, inventory, action) == (
        1, bounds, [(110, 75), (110, 115)],
    )


def test_playlist_header_match_tolerates_split_words_and_l_i_swaps():
    label = organize._playlist_label
    assert organize._header_matches("De Ita", label("Delta"))
    assert organize._header_matches("Track II", label("Track 11"))
    assert organize._header_matches("Drop Lead B..", label("Drop Lead Bus"))
    assert not organize._header_matches("Track 12", label("Track 11"))


def test_playlist_merges_two_ocr_readings_of_the_same_row(monkeypatch, inventory):
    from fl_studio_mcp.utils import arrangement_windows

    bounds = (0, 0, 800, 600)
    window = SimpleNamespace(rect=lambda _: bounds, _check_point=lambda *_: None)
    inventory["playlist"][1]["name"] = "Track 11"
    records = [
        {"text": "Drums", "rect": (80, 70, 140, 80)},
        {"text": "Track II", "rect": (80, 100, 140, 110)},
        {"text": "Track 11", "rect": (81, 101, 141, 111)},
    ]
    grid = SimpleNamespace(
        ruler_y=40, canvas_left=250, canvas_boundary_source="playlist_horizontal_scroller",
    )
    monkeypatch.setattr(arrangement_windows, "_playlist", lambda _: 1)
    monkeypatch.setattr(arrangement_windows, "_scan", lambda *_, **kwargs: records)
    monkeypatch.setattr(arrangement_windows, "_calibrate", lambda *_, **kwargs: grid)
    monkeypatch.setattr(arrangement_windows, "_native_canvas_boundary", lambda *_: grid)
    action = {"source": 2, "destination": 1}
    assert organize._locate_playlist(window, inventory, action)[2][0] == (110, 105)


def test_playlist_waits_for_the_scroll_to_start_and_settle(monkeypatch):
    frames = iter(["old", "old", "moving", "new", "new"])
    monkeypatch.setattr(organize, "_playlist_headers_image", lambda _: next(frames))
    monkeypatch.setattr(organize.time, "sleep", lambda _: None)
    organize._wait_playlist_still(None, deadline=float("inf"), before="old", start_wait=60)
    assert next(frames, "done") == "done"


def test_playlist_still_view_returns_after_the_start_wait(monkeypatch):
    clock = iter(range(100))
    monkeypatch.setattr(organize.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(organize.time, "sleep", lambda _: None)
    monkeypatch.setattr(organize, "_playlist_headers_image", lambda _: "same")
    organize._wait_playlist_still(None, deadline=1000, before="same", start_wait=2, timeout=50)


def test_white_text_keeps_only_near_white_pixels():
    from PIL import Image

    from fl_studio_mcp.utils.arrangement_windows import white_text

    picture = Image.new("RGB", (3, 1))
    picture.putpixel((0, 0), (240, 240, 240))  # header text
    picture.putpixel((1, 0), (200, 180, 80))   # yellow track colour
    picture.putpixel((2, 0), (40, 45, 50))     # dark background
    result = white_text(picture)
    assert [result.getpixel((x, 0)) for x in range(3)] == [
        (0, 0, 0), (255, 255, 255), (255, 255, 255),
    ]


def test_playlist_keeps_cursor_at_track_until_wheel_is_acknowledged(monkeypatch, inventory):
    key = SimpleNamespace(shift="shift")
    monkeypatch.setitem(sys.modules, "pynput.keyboard", SimpleNamespace(Key=key))
    monkeypatch.setattr(organize.time, "sleep", lambda _: None)
    held = set()
    mouse = SimpleNamespace(position=(0, 0), scroll=lambda *_: None)
    window = SimpleNamespace(
        mouse=mouse, keyboard=SimpleNamespace(press=held.add, release=held.remove),
        require_foreground=lambda: None, _check_point=lambda *_: None,
    )
    seen = []

    def acknowledge(conn, action, before, after, deadline):
        assert mouse.position == (110, 90)
        assert not held
        seen.append(action["destination"])

    monkeypatch.setattr(organize, "_verified_probe", acknowledge)
    action = {"kind": "playlist", "action": "move", "source": 2, "destination": 1, "steps": 1}
    organize._send_playlist_wheels(
        None, inventory, action, window, float("inf"), {"playlist": 0}, [(110, 90)], 1,
        organize._MoveProgress(),
    )
    assert seen == [1]
    assert mouse.position == (0, 0)


def test_dry_run_and_stop_after_mismatch(monkeypatch, inventory):
    state = with_ids(inventory)
    a, b = [row["id"] for row in state["patterns"][:2]]
    plan = {
        "revision": inventory["revision"],
        "patterns": {"order": [b, a], "edits": {a: {"name": "One", "color": 123}}},
    }
    observed = inventory
    log = []

    def issue(conn, actual, action, window, deadline, durations, progress):
        nonlocal observed
        log.append(action)
        observed = predict(actual, action)
        if len(log) == 2:
            observed["patterns"][1]["name"] = "Unexpected"

    monkeypatch.setattr(organize, "_inventory", lambda _: observed)
    monkeypatch.setattr(organize, "_issue", issue)
    monkeypatch.setattr(
        organize, "_command",
        lambda conn, command, params, **kw: {"view": action_view(observed, params)},
    )
    result = organize._apply(None, plan, True, 30)
    assert result["success"] and len(result["actions"]) == 3
    assert not log
    result = organize._apply(None, plan, False, 30)
    assert not result["success"]
    assert result["completed"] == log[:1]
    assert result["unverified_action"] == log[1]
    assert result["current_state"]["patterns"][1]["name"] == "Unexpected"
    assert result["last_verified_positions"]["patterns"][a] == 2
    assert len(log) == 2


def test_full_inventory_is_read_at_entry_and_exit(monkeypatch, inventory):
    key = with_ids(inventory)["patterns"][0]["id"]
    plan = {"revision": inventory["revision"], "patterns": {"edits": {key: {"color": 7}}}}
    observed = inventory
    full_reads = []

    def read(conn):
        full_reads.append(observed)
        return observed

    def issue(conn, state, action, window, deadline, durations, progress):
        nonlocal observed
        observed = predict(state, action)
        observed["channels"][0]["target_mixer"] = 0

    monkeypatch.setattr(organize, "_inventory", read)
    monkeypatch.setattr(organize, "_issue", issue)
    monkeypatch.setattr(
        organize, "_command",
        lambda conn, command, params, **kw: {"view": action_view(observed, params)},
    )
    result = organize._apply(None, plan, False, 30)
    assert len(full_reads) == 2
    assert not result["success"]
    assert result["error"] == "Final inventory differs in channels"
    assert len(result["completed"]) == 1


def test_revision_is_bound_to_the_named_project_window(inventory):
    window = SimpleNamespace(root=2, process_id=5, text=lambda _: "Original.flp - FL Studio 2026")
    mailbox = SimpleNamespace(send_command=lambda *a, **kw: {"success": True, "state": inventory})
    first = organize._inventory(organize._ProjectConnection(mailbox, window))
    window.text = lambda _: "Disposable.flp - FL Studio 2026"
    second = organize._inventory(organize._ProjectConnection(mailbox, window))
    assert first["revision"] != second["revision"]


@pytest.mark.parametrize("change", ["caption", "pid"])
def test_switch_with_same_controller_metadata_stops_even_before_recovery(inventory, change):
    title = "Original.flp - FL Studio 2026"
    window = SimpleNamespace(root=2, process_id=5, text=lambda _: title)
    requests = []

    def send(command, params, *, timeout):
        nonlocal title
        requests.append(command)
        if command == "organize.inventory":
            return {"success": True, "state": inventory}
        if change == "caption":
            title = "Disposable.flp - FL Studio 2026"
        else:
            window.process_id = 6
        return {"success": True}

    conn = organize._ProjectConnection(SimpleNamespace(send_command=send), window)
    state = with_ids(organize._inventory(conn))
    key = state["patterns"][0]["id"]
    result = organize._apply(conn, {
        "revision": state["revision"], "patterns": {"edits": {key: {"name": "One", "color": 123}}},
    }, False, 10)
    assert result["success"] is False
    assert result["completed"] == []
    assert result["current_state"] is None
    assert "project window changed" in result["current_state_error"]
    assert requests == ["organize.inventory", "organize.inventory", "organize.set"]


def _fake_keyboard(monkeypatch):
    key = SimpleNamespace(alt="alt", up="up", shift="shift")
    monkeypatch.setitem(sys.modules, "pynput.keyboard", SimpleNamespace(Key=key))
    pressed = []
    released = []
    window = SimpleNamespace(
        keyboard=SimpleNamespace(press=pressed.append, release=released.append),
        require_foreground=lambda: None,
    )
    return window, pressed, released


def test_channel_confirms_rack_focus_before_each_key(monkeypatch, inventory):
    window, pressed, released = _fake_keyboard(monkeypatch)
    replies = iter((
        {"success": True, "rack_focused": True, "selected_channel": 2},
        {"success": True, "rack_focused": False, "selected_channel": 1},
    ))
    conn = SimpleNamespace(send_command=lambda *a, **kw: next(replies))
    monkeypatch.setattr(organize, "_verified_probe", lambda *a, **kw: None)
    progress = organize._MoveProgress()
    with pytest.raises(RuntimeError, match="lost its ready state"):
        organize._move_channels(
            conn, with_ids(inventory),
            {"kind": "channels", "action": "move", "source": 2, "destination": 0},
            window, float("inf"), {"channels": 0}, progress,
        )
    assert pressed == ["alt", "up"] and released == ["up", "alt"]
    assert (progress.issued, progress.verified) == (1, 1)


def test_channel_timeout_never_reissues_an_unacknowledged_key(monkeypatch, inventory):
    window, pressed, _ = _fake_keyboard(monkeypatch)
    now = 0

    def sleep(delay):
        nonlocal now
        now += delay

    monkeypatch.setattr(organize.time, "monotonic", lambda: now)
    monkeypatch.setattr(organize.time, "sleep", sleep)
    action = {"kind": "channels", "action": "move", "source": 1, "destination": 0}
    conn = SimpleNamespace(send_command=lambda *a, **kw: {
        "success": True, "rack_focused": True, "selected_channel": 1,
    })
    monkeypatch.setattr(
        organize, "_command",
        lambda conn, command, params, **kw: {"view": action_view(inventory, params)},
    )
    progress = organize._MoveProgress()
    with pytest.raises(RuntimeError, match="timed out waiting for channels readback"):
        organize._move_channels(
            conn, with_ids(inventory), action, window, 1, {"channels": 0}, progress,
        )
    assert pressed == ["alt", "up"]
    assert now == 1 and (progress.issued, progress.verified) == (1, 0)


def test_playlist_rechecks_hit_target_after_pressing_shift(monkeypatch, inventory):
    window, pressed, released = _fake_keyboard(monkeypatch)
    window.mouse = SimpleNamespace(position=(0, 0), scroll=lambda *a: pytest.fail("wheel was sent"))
    monkeypatch.setattr(organize.time, "sleep", lambda _: None)

    def check(hwnd, point):
        if pressed:
            raise RuntimeError("Track header is now obstructed")

    window._check_point = check
    progress = organize._MoveProgress()
    with pytest.raises(RuntimeError, match="obstructed"):
        organize._send_playlist_wheels(
            None, inventory, {"kind": "playlist", "source": 2, "destination": 1, "steps": 1},
            window, float("inf"), {"playlist": 0}, [(110, 90)], 1, progress,
        )
    assert released == ["shift"] and progress.issued == 0


@pytest.mark.parametrize(("kind", "first"), [("channels", 0), ("playlist", 1)])
def test_partial_prefix_is_reported_when_current_inventory_is_unavailable(
    monkeypatch, inventory, kind, first,
):
    a, b, c = [row["id"] for row in with_ids(inventory)[kind]]
    reads = 0

    def read(conn):
        nonlocal reads
        reads += 1
        if reads > 1:
            raise RuntimeError("Mailbox read failed")
        return inventory

    def issue(conn, state, action, window, deadline, durations, progress):
        progress.issued, progress.verified = 2, 1
        raise RuntimeError("Second action was unverified")

    monkeypatch.setattr(organize, "_inventory", read)
    monkeypatch.setattr(organize, "_issue", issue)
    monkeypatch.setattr(organize, "_command", lambda *a: read(None))
    result = organize._apply(None, {
        "revision": inventory["revision"], kind: {"order": [c, a, b]},
    }, False, 30)
    assert result["completed"][0]["partial"]
    assert result["completed"][0]["destination"] == first + 1
    assert result["unverified_action"]["source"] == first + 1
    assert result["unverified_action"]["destination"] == first
    assert result["last_verified_positions"][kind] == {a: first, c: first + 1, b: first + 2}
    assert result["current_state"] is None
    assert result["current_state_error"] == "Mailbox read failed"


def test_scoped_prefix_can_be_inferred_from_failure_readback(monkeypatch, inventory):
    a, b, c = [row["id"] for row in with_ids(inventory)["patterns"]]
    observed = inventory

    def issue(conn, state, action, window, deadline, durations, progress):
        nonlocal observed
        progress.issued = action["steps"]
        observed = predict(state, {**action, "destination": 2, "steps": 1})
        raise RuntimeError("Pattern interval did not finish")

    monkeypatch.setattr(organize, "_inventory", lambda conn: observed)
    monkeypatch.setattr(organize, "_issue", issue)
    result = organize._apply(None, {
        "revision": inventory["revision"], "patterns": {"order": [c, a, b]},
    }, False, 30)
    assert result["completed"][0]["steps"] == 1
    assert result["unverified_action"]["source"] == 2
    assert result["last_verified_positions"]["patterns"] == {a: 1, c: 2, b: 3}
    assert result["current_state_error"] is None
