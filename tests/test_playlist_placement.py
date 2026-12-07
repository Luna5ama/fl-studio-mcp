"""Snapshot occupancy and exact one-action verification for production placement."""

from contextlib import nullcontext
from copy import deepcopy
from types import SimpleNamespace

import pytest

from fl_studio_mcp.utils import playlist_placement as placement


def clip(pattern=18, track=21, position=6144, length=3072, index=0):
    return {"pattern": pattern, "channel": None, "track": track, "position": position,
            "length": length, "end_ticks": position + length, "arrangement": 0,
            "snapshot_clip_index": index, "group": 0, "pattern_channels": [16]}


def snapshots():
    before = {"notes": [{"pattern": 18, "channel": 16}], "channels": [],
              "patterns": [], "clips": [clip(pattern=2, track=6, position=0)]}
    after = deepcopy(before)
    after["clips"][0]["snapshot_clip_index"] = 7  # parser enumeration is not identity
    after["clips"].append(clip(index=2))
    return before, after


def test_exact_clip_diff_preserves_original_clips_and_notes():
    before, after = snapshots()
    assert placement.verify_one_clip(before, after, 18, 21, 6144, 3072)["pattern"] == 18


@pytest.mark.parametrize("failure", [
    "notes", "missing_old", "duplicate", "source", "start", "length", "arrangement",
])
def test_exact_diff_rejects_changed_music_or_uncertain_content(failure):
    before, after = snapshots()
    if failure == "notes":
        after["notes"] = []
    elif failure == "missing_old":
        del after["clips"][0]
    elif failure == "duplicate":
        after["clips"].append(clip(index=3))
    else:
        key = {"source": "pattern", "start": "position", "length": "length",
               "arrangement": "arrangement"}[failure]
        after["clips"][-1][key] += 1
    with pytest.raises(RuntimeError):
        placement.verify_one_clip(before, after, 18, 21, 6144, 3072)


@pytest.mark.parametrize("existing", [clip(), clip(pattern=19, position=7000)])
def test_preflight_rejects_duplicates_and_full_interval_overlap(existing):
    with pytest.raises(ValueError):
        placement._destination_empty({"clips": [existing]}, 18, 21, 6144, 3072)


def test_preflight_allows_adjacent_clips_but_rejects_other_arrangements():
    placement._destination_empty({"clips": [clip(position=3072)]}, 18, 21, 6144, 3072)
    with pytest.raises(ValueError, match="single arrangement"):
        placement._destination_empty({"clips": [dict(clip(track=3), arrangement=1)]},
                                     18, 21, 6144, 3072)


def test_caption_ocr_confusable_resolves_only_against_unique_live_catalog():
    records = [{"words": [{"text": t} for t in "Hook Response vl".split()]}]
    placement._caption_matches(records, ["Hook Response v1", "Hook Theme v1"], "Hook Response v1")
    with pytest.raises(RuntimeError, match="ambiguous|collision"):
        placement._caption_matches(records, ["Hook Response v1", "Hook Response vl"],
                                   "Hook Response v1")
    with pytest.raises(RuntimeError, match="missing|truncated"):
        placement._caption_matches(records[:-1], ["Hook Response v1"], "Hook Response v1")


@pytest.mark.parametrize("hint", ["15:12:22", "17:05:00", "Hook Response v1", "17:01:25"])
def test_stale_scroll_or_nonblank_pointer_hint_cannot_authorize_draw(monkeypatch, hint):
    monkeypatch.setattr(placement.native, "_move_pointer", lambda *args: None)
    monkeypatch.setattr(placement.time, "sleep", lambda *args: None)
    monkeypatch.setattr(placement.native, "_command", lambda *args: {"hint": hint})
    with pytest.raises(RuntimeError, match="pointer-time"):
        placement._target_hint(None, None, 1, (2, 3), 17)


def test_save_failure_after_one_draw_never_retries_content_action(monkeypatch, tmp_path):
    before, _ = snapshots()
    clicks = []
    window = SimpleNamespace(click=lambda point: clicks.append(point),
                             _check_point=lambda *args: None)
    grid = SimpleNamespace(point=lambda *args: (400, 500))
    monkeypatch.setattr(placement, "FLWindows", lambda: nullcontext(window))
    monkeypatch.setattr(placement, "_ready", lambda *args: None)
    monkeypatch.setattr(placement, "read_bound_snapshot", lambda *args: before)
    monkeypatch.setattr(placement, "_prepare_view", lambda *args: {
        "timing": {"ticks_per_bar": 384, "ppq": 96}, "source": {"length_steps": 128},
    })
    monkeypatch.setattr(placement, "_stable_view", lambda *args: (1, grid, [], []))
    monkeypatch.setattr(placement, "_placement_view", lambda *args: (1, grid, [], []))
    monkeypatch.setattr(placement.native, "_view_signature", lambda *args: "stable")
    monkeypatch.setattr(placement.native, "_same_view", lambda *args: True)
    monkeypatch.setattr(placement.native, "_snap_bar", lambda *args: None)
    monkeypatch.setattr(placement.native, "_command", lambda *args: {"routes": []})
    monkeypatch.setattr(placement, "_draw_source", lambda *args: {})
    monkeypatch.setattr(placement, "_target_hint", lambda *args: "17:01:04")
    monkeypatch.setattr(placement, "prepare_playlist", lambda *args: None)

    def fail(*args):
        raise TimeoutError("Save completion uncertain")

    monkeypatch.setattr(placement, "save_project_file", fail)
    result = placement.place_exact(None, 18, "Hook Response v1", 21, 17,
                                   "source.flp", "hash", str(tmp_path / "new.flp"), [])
    assert result["status"] == "unknown" and result["draw_attempted"] is True
    assert result["automatic_retry_allowed"] is False and clicks == [(400, 500)]


def test_occupied_hint_can_be_inspected_but_never_authorizes_draw(monkeypatch):
    monkeypatch.setattr(placement.native, "_move_pointer", lambda *args: None)
    monkeypatch.setattr(placement.time, "sleep", lambda *args: None)
    monkeypatch.setattr(placement.native, "_command", lambda *args: {
        "hint": "17:01:00 for 8:00:00",
    })
    assert placement._target_hint(None, None, 1, (2, 3), 17, True).endswith("8:00:00")
    with pytest.raises(RuntimeError):
        placement._target_hint(None, None, 1, (2, 3), 17)
