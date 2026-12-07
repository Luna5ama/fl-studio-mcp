"""One guarded Playlist Draw action, verified by an immutable saved-snapshot diff."""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections import Counter

from fl_studio_mcp.tools.snapshot import read_bound_snapshot
from fl_studio_mcp.utils import arrangement_windows as native
from fl_studio_mcp.utils.project_files_windows import (
    output_path,
    prepare_playlist,
    save_project_file,
)
from fl_studio_mcp.utils.windows_ui import FLWindows


def _ready(connection):
    caps = native._command(connection, "system.getCapabilities")
    transport = native._command(connection, "transport.getStatus")
    if (not caps.get("safe_to_edit") or caps.get("popup_open")
            or transport["is_playing"] or transport["is_recording"]):
        raise RuntimeError("Playlist placement requires editable FL and stopped transport")


def _caption_matches(records, names, expected):
    # FL26 small caption renders 'v1' as OCR 'vl'. Decode only these known glyph
    # confusables against the COMPLETE live source catalog; collisions fail closed.
    def key(value):
        return native._normal(value).translate(str.maketrans({"1": "l", "i": "l"}))

    candidates = set()
    for record in records:
        words = record["words"]
        for first in range(len(words)):
            for end in range(first + 1, len(words) + 1):
                observed = " ".join(w["text"] for w in words[first:end])
                matches = [name for name in names if key(name) == key(observed)]
                if matches:
                    candidates.update(matches)
    if candidates != {expected}:
        raise RuntimeError("Playlist current clip source is missing, truncated or ambiguous")
    if sum(key(name) == key(expected) for name in names) != 1:
        raise RuntimeError("Playlist source caption has a confusable identity collision")


def _draw_source(window, connection, hwnd, prepared, expected):
    source = prepared["source"]
    actual = native._command(connection, "arrangement.getPattern", {"index": source["index"]})
    if (not actual["pattern"]["active"] or actual["pattern"]["name"] != expected
            or source["name"] != expected or source["name_occurrences"] != 1):
        raise RuntimeError("Active source pattern identity differs from the placement target")
    captions = [h for h in window.children(hwnd, class_name="TNewCaption")
                if window.text(h).startswith("Playlist -")]
    if len(captions) != 1:
        raise RuntimeError("Expected one native Playlist source caption")
    rect = window.rect(captions[0])
    records = native._scan(window, hwnd, rect)
    _caption_matches(records, prepared["source_names"], expected)
    # This slice supports the project's default, single Arrangement (index 0).
    # Never silently draw into another active arrangement with the same pattern.
    suffixes = [m[1] for r in records if (m := re.search(
        r"\bPlaylist\s*-\s*Arrangement\s+(.+)$", r["text"]
    ))]
    glyphs = str.maketrans({"1": "l", "i": "l"})
    if not any(native._normal(s).translate(glyphs) == native._normal(expected).translate(glyphs)
               for s in suffixes):
        raise RuntimeError("Expected the default Arrangement and exact current source in caption")
    return {"pattern_index": source["index"], "pattern_name": expected,
            "verification": "active_midi_pattern_and_unique_playlist_source_caption",
            "caption_records": [r["text"] for r in records]}


def _prepare_view(connection, pattern_index, expected_pattern, track, bar):
    for value in (pattern_index, track, bar):
        if type(value) is not int or value < 1:
            raise ValueError("pattern, track and start_bar must be positive integers")
    _ready(connection)
    # Native scrollWindow uses track/bar semantics. Leave four bars of margin so
    # the requested boundary is not clipped at the ruler's left edge.
    prepared = native._command(connection, "arrangement.preparePlaylist", {
        "pattern_index": pattern_index, "track": track, "bar": max(1, bar - 4),
    })
    if prepared["source"]["name"] != expected_pattern:
        raise ValueError("Expected pattern name differs from the live source")
    return prepared


def _stable_view(window, connection, prepared, track):
    previous = None
    for _ in range(5):
        try:
            current = _placement_view(window, prepared)
        except RuntimeError as exc:
            if "Cannot calibrate at least three bar labels" not in str(exc):
                raise
            previous = None
            time.sleep(0.2)
            continue
        hwnd, grid, _, _ = current
        signature = native._view_signature(window, hwnd, grid, [track])
        if previous is not None and native._same_view(previous, signature):
            return current
        previous = signature
        time.sleep(0.15)
    raise RuntimeError("Playlist scrolling did not settle to a stable calibrated viewport")


def _placement_view(window, prepared):
    """Calibrate the destination's local ruler, not irrelevant distant labels."""
    hwnd = native._playlist(window)
    bounds = native._scan_bounds(window.rect(hwnd))
    _, _, _, strip = native._ruler_strip(window, hwnd, bounds)
    local = (strip[0], strip[1], min(strip[2], strip[0] + 768), strip[3])
    records = native._scan(window, hwnd, local)
    ruler = native._calibrate(records, [], bounds, require_tracks=False)
    readings = []
    left = max(bounds[0], strip[0] - 160)
    for top in range(strip[3], bounds[3], 280):
        readings.extend(native._scan(window, hwnd, (
            left, top, strip[0], min(top + 300, bounds[3]),
        )))
    records = native._merge_header_readings(
        records, readings, [t["name"] for t in prepared["tracks"]],
        left, strip[0], ruler.ruler_y,
    )
    grid = native._calibrate(records, prepared["tracks"], bounds)
    grid.canvas_left = strip[0]
    grid.canvas_boundary_source = "owned_playlist_scroller_and_local_ruler"
    return hwnd, grid, [], records


def _target_hint(window, connection, hwnd, point, bar, allow_existing=False):
    native._move_pointer(window, hwnd, point)
    time.sleep(0.2)
    first = native._command(connection, "arrangement.getHint")["hint"]
    time.sleep(0.08)
    second = native._command(connection, "arrangement.getHint")["hint"]
    observed = second
    if allow_existing and re.fullmatch(r"\d+:\d+:\d+ for \d+:\d+:\d+", observed):
        observed = observed.split(" for ", 1)[0]
    match = re.fullmatch(r"(\d+):(\d+):(\d+)", observed)
    # OCR glyph boxes have a small bearing relative to the grid line. Require
    # the intended bar's first beat; Bar snap supplies the exact boundary, and
    # saved-snapshot ticks are the final authority (never the pointer hint alone).
    if (first != second or match is None or int(match[1]) != bar
            or not 1 <= int(match[2]) <= 4 or not 0 <= int(match[3]) < 24):
        raise RuntimeError("Host pointer-time hint does not confirm the target bar's first beat: "
                           + repr((first, second)))
    return second


def inspect_placement(connection, pattern_index, expected_pattern, track, bar):
    prepared = _prepare_view(connection, pattern_index, expected_pattern, track, bar)
    with FLWindows() as window:
        hwnd, grid, _, _ = _stable_view(window, connection, prepared, track)
        source = _draw_source(window, connection, hwnd, prepared, expected_pattern)
        point = grid.point(track, bar)
        window._check_point(hwnd, point)
        hint = _target_hint(window, connection, hwnd, point, bar, True)
        return {"success": True, "content_read_only": True,
                "pid": window.process_id, "project_title": window.text(window.root),
                "source": source, "track": track, "start_bar": bar,
                "start_ticks": (bar - 1) * prepared["timing"]["ticks_per_bar"],
                "point": point, "grid": vars(grid), "target_hint": hint,
                "existing_clip_hint": " for " in hint,
                "changes": "Playlist focus/viewport, active pattern and Draw tool only"}


def _clip_counter(clips):
    return Counter(json.dumps({k: v for k, v in c.items() if k != "snapshot_clip_index"},
                              sort_keys=True) for c in clips)


def verify_one_clip(before, after, pattern_index, track, start, length):
    for field in ("notes", "channels", "patterns"):
        if before[field] != after[field]:
            raise RuntimeError("Saved " + field + " changed during placement")
    old, new = _clip_counter(before["clips"]), _clip_counter(after["clips"])
    additions = list((new - old).elements())
    if old - new or len(additions) != 1 or len(after["clips"]) != len(before["clips"]) + 1:
        raise RuntimeError("Expected exactly one new clip and no changed original clips")
    clip = json.loads(additions[0])
    if any(clip[k] != v for k, v in {
        "pattern": pattern_index, "channel": None, "track": track, "arrangement": 0,
        "position": start, "length": length, "end_ticks": start + length,
    }.items()):
        raise RuntimeError("Saved clip source/track/start/length differs from requested placement")
    return clip


def _destination_empty(snapshot, pattern_index, track, start, length):
    for clip in snapshot["clips"]:
        if clip["track"] != track:
            continue
        if clip["pattern"] == pattern_index and clip["position"] == start:
            raise ValueError("Exact source/start/track already exists; no second Draw is allowed")
        if clip["position"] < start + length and clip["end_ticks"] > start:
            raise ValueError("Destination overlaps a saved clip; no Draw was attempted")
    if any(c["arrangement"] != 0 for c in snapshot["clips"]):
        raise ValueError("This guarded placement currently supports a single arrangement only")


def place_exact(connection, pattern_index, expected_pattern, track, bar,
                snapshot_path, expected_sha256, save_path, reference_paths):
    clicked = False
    saved = None
    try:
        destination = output_path(save_path, ".flp", False)
        _ready(connection)
        before = read_bound_snapshot(
            connection, snapshot_path, expected_sha256, reference_paths, True
        )
        routes = native._command(connection, "routing.get", {"include_disabled": False})["routes"]
        prepared = _prepare_view(connection, pattern_index, expected_pattern, track, bar)
        start = (bar - 1) * prepared["timing"]["ticks_per_bar"]
        length = prepared["source"]["length_steps"] * prepared["timing"]["ppq"] // 4
        if length <= 0:
            raise ValueError("Source pattern length is not positive")
        _destination_empty(before, pattern_index, track, start, length)
        with FLWindows() as window:
            hwnd, grid, _, _ = _stable_view(window, connection, prepared, track)
            grid.point(track, bar)
            _draw_source(window, connection, hwnd, prepared, expected_pattern)
            native._snap_bar(window, connection)
            hwnd, grid, _, _ = _stable_view(window, connection, prepared, track)
            signature = native._view_signature(window, hwnd, grid, [track])
            source = _draw_source(window, connection, hwnd, prepared, expected_pattern)
            _, checked, _, _ = _placement_view(window, prepared)
            checked_signature = native._view_signature(window, hwnd, checked, [track])
            if not native._same_view(signature, checked_signature):
                raise RuntimeError("Playlist target geometry changed before Draw")
            point = checked.point(track, bar)
            window._check_point(hwnd, point)
            hint = _target_hint(window, connection, hwnd, point, bar)
            _ready(connection)
            # Exactly one content action. All failures after here require inspection.
            clicked = True
            window.click(point)
        prepare_playlist(connection)
        saved = save_project_file(destination, False, 30)
        sha256 = hashlib.sha256(destination.read_bytes()).hexdigest()
        after = read_bound_snapshot(connection, str(destination), sha256, reference_paths, True)
        clip = verify_one_clip(before, after, pattern_index, track, start, length)
        actual_routes = native._command(connection, "routing.get", {
            "include_disabled": False,
        })["routes"]
        if routes != actual_routes:
            raise RuntimeError("Mixer routes changed during placement")
        _ready(connection)
        return {"success": True, "status": "placed_and_saved", "draw_actions": 1,
                "clip": clip, "source": source, "path": str(destination), "sha256": sha256,
                "pointer_time_hint": hint,
                "clip_count_before": len(before["clips"]), "clip_count_after": len(after["clips"]),
                "notes_preserved": len(after["notes"]), "mixer_routes_preserved": True,
                "reference_isolation_verified": after["reference_isolation_verified"],
                "verification": "one_draw_and_saved_snapshot_exact_diff",
                "project_changed": False}
    except (OSError, ValueError, RuntimeError, TimeoutError) as exc:
        return {"success": False, "status": "unknown" if clicked else "rejected",
                "error": str(exc), "draw_attempted": clicked, "saved_file": saved,
                "inspect_project_before_retry": clicked, "automatic_retry_allowed": False}
