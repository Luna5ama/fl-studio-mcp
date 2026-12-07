"""Run verified project organization plans over the controller mailbox."""
import hashlib
import sys
import time
from dataclasses import dataclass

from fl_studio_mcp.utils.connection import get_connection
from fl_studio_mcp.utils.organize_plan import (
    KINDS,
    action_view,
    compile_plan,
    differences,
    predict,
    with_ids,
)


class _ProjectConnection:
    """Bind mailbox traffic and desktop input to one named FLP window."""

    def __init__(self, conn, window):
        self.conn = conn
        self.window = window
        self.identity = self._read_identity()
        self.invalid = False

    def _read_identity(self):
        window = self.window
        title = window.text(window.root)
        name, separator, _ = title.rpartition(" - FL Studio")
        name = name.strip().strip("*").strip()
        if not separator or not name.casefold().endswith(".flp"):
            raise RuntimeError("Cannot identify the current .flp in the FL Studio main window")
        return window.process_id, window.root, name

    def check(self):
        if not self.invalid:
            try:
                if self._read_identity() == self.identity:
                    return
            except (RuntimeError, OSError):
                pass
            self.invalid = True
        raise RuntimeError("The FL Studio project window changed or became unavailable")

    def send_command(self, action, params=None, *, timeout):
        self.check()
        try:
            result = self.conn.send_command(action, params, timeout=timeout)
        finally:
            self.check()
        if action == "organize.inventory" and result.get("success"):
            state = result["state"]
            revision = repr((self.identity, state["revision"])).encode("utf-8")
            digest = hashlib.sha256(revision).hexdigest()
            result = {**result, "state": {**state, "revision": digest}}
        return result


@dataclass
class _MoveProgress:
    issued: int = 0
    verified: int = 0


def _check_input_project(conn):
    if isinstance(conn, _ProjectConnection):
        conn.check()


def _command(conn, command, params=None, *, timeout=6):
    response = conn.send_command(f"organize.{command}", params, timeout=timeout)
    if not response.get("success") or response.get("error"):
        raise RuntimeError(response.get("error") or f"FL organization {command} failed")
    return response


def _inventory(conn):
    return _command(conn, "inventory")["state"]


def _playlist_label(name):
    # Windows OCR reads the thin FL header separator "|" as a standalone "I".
    return " ".join(name.replace("|", " I ").casefold().split())


def _ocr_fold(text):
    # OCR splits words ("De Ita") and swaps l/I/i/1; compare without either.
    return "".join(text.split()).translate(str.maketrans("i1|", "lll"))


def _header_matches(text, label):
    text = _playlist_label(text).replace("…", "...")
    if text.endswith(".."):
        prefix = text.rstrip(".").rstrip()
        return len(prefix) >= 5 and _ocr_fold(label).startswith(_ocr_fold(prefix))
    return _ocr_fold(text) == _ocr_fold(label)


class _UnreadablePlaylistHeaders(RuntimeError):
    pass


def _locate_playlist(window, state, action):
    from fl_studio_mcp.utils.arrangement_windows import (
        _calibrate,
        _native_canvas_boundary,
        _playlist,
        _scan,
    )

    hwnd = _playlist(window)
    bounds = window.rect(hwnd)
    rows = state["playlist"]
    index = action["source"]
    destination = action["destination"]
    direction = -1 if destination < index else 1
    labels = {row["index"]: _playlist_label(row["name"]) for row in rows}
    # Every visible track name can anchor the header column; with only the
    # interval's rows, a short interval whose labels the first OCR pass
    # garbled would skip the enhanced passes entirely.
    records = _scan(window, hwnd, tracks=rows)
    grid = _calibrate(records, rows, bounds, require_tracks=False)
    grid = _native_canvas_boundary(window, hwnd, grid, records)
    if grid.canvas_boundary_source != "playlist_horizontal_scroller":
        raise RuntimeError("Cannot verify the Playlist header boundary")
    headers = [
        record for record in records
        if record["rect"][2] < grid.canvas_left
        and record["rect"][1] > grid.ruler_y + 6
        and record["rect"][3] < bounds[3] - 15
    ]
    points = []
    column = None
    for row in range(index, destination + direction, direction):
        matches = []
        for record in headers:
            left, top, right, bottom = record["rect"]
            if column is not None and abs(left - column) > 16:
                continue
            if _header_matches(record["text"], labels[row]) and sum(
                _header_matches(record["text"], label) for label in labels.values()
            ) == 1:
                matches.append((left, top, right, bottom))
        # Several OCR passes can read the same label ("Track 11", "Track II").
        matches = [
            match for n, match in enumerate(matches)
            if not any(
                abs((match[1] + match[3]) - (other[1] + other[3])) <= 12
                for other in matches[:n]
            )
        ]
        if len(matches) != 1:
            raise _UnreadablePlaylistHeaders(
                f"Cannot uniquely locate Playlist track {row} on screen"
            )
        left, top, right, bottom = matches[0]
        if column is None:
            column = left
        point = (round((left + right) / 2), round((top + bottom) / 2))
        if points and direction * (point[1] - points[-1][1]) <= 5:
            raise RuntimeError("Playlist track headers do not match the planned order")
        window._check_point(hwnd, point)
        points.append(point)
    x = points[0][0]
    if direction == 1:
        source_height = points[1][1] - points[0][1]
        points = [(x, y - source_height) for _, y in points[1:]]
    else:
        points = [(x, y) for _, y in points[:-1]]
    return hwnd, bounds, points


def _send_playlist_wheels(conn, state, action, window, deadline, durations, points, hwnd, progress):
    from pynput.keyboard import Key

    kind = action["kind"]
    source = action["source"]
    stride = -1 if action["destination"] < source else 1
    original_pointer = window.mouse.position
    last_point = None
    started = time.monotonic()
    try:
        for point in points:
            if time.monotonic() >= deadline:
                raise RuntimeError("Organization timed out during the native move")
            single = {**action, "source": source, "destination": source + stride, "steps": 1}
            _check_input_project(conn)
            window.require_foreground()
            last_point = point
            window._check_point(hwnd, last_point)
            window.mouse.position = last_point
            time.sleep(0.055)
            window.require_foreground()
            if window.mouse.position != last_point:
                raise RuntimeError("The mouse moved before the Playlist scroll")
            window.keyboard.press(Key.shift)
            try:
                _check_input_project(conn)
                window.require_foreground()
                if window.mouse.position != last_point:
                    raise RuntimeError("The mouse moved before the Playlist scroll")
                window._check_point(hwnd, last_point)
                progress.issued += 1
                window.mouse.scroll(0, -stride)
            finally:
                window.keyboard.release(Key.shift)
            # FL can resolve the wheel's track after Windows queues the event.
            # Keep the pointer over that header until the two rows confirm it.
            before = action_view(state, single)
            state = predict(state, single)
            time.sleep(0.08)
            _verified_probe(conn, single, before, action_view(state, single), deadline)
            progress.verified += 1
            source += stride
    finally:
        if last_point is not None and window.mouse.position == last_point:
            window.mouse.position = original_pointer
        durations[kind] += time.monotonic() - started
    # Windows can deliver the final input after the injection call returns.
    # Let FL process that event before inspecting the resulting permutation.
    time.sleep(0.12)


def _rack_position(conn, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise RuntimeError("Organization timed out waiting for the Channel Rack")
    status = conn.send_command("projectFiles.status", timeout=min(remaining, 2))
    if (
        not status.get("success") or not status.get("rack_focused")
        or status.get("playing") or status.get("popup_open")
    ):
        raise RuntimeError("Channel Rack lost its ready state during the move")
    return status["selected_channel"]


def _move_channels(conn, state, action, window, deadline, durations, progress):
    """Pace native shortcuts by the selected index, keeping Alt free between them."""
    from pynput.keyboard import Key

    for source in range(action["source"], action["destination"], -1):
        if _rack_position(conn, deadline) != source:
            raise RuntimeError("Channel Rack selection changed before the shortcut")
        window.require_foreground()
        started = time.monotonic()
        window.keyboard.press(Key.alt)
        try:
            _check_input_project(conn)
            window.require_foreground()
            progress.issued += 1
            window.keyboard.press(Key.up)
            window.keyboard.release(Key.up)
        finally:
            window.keyboard.release(Key.alt)
            durations["channels"] += time.monotonic() - started
        single = {**action, "source": source, "destination": source - 1, "steps": 1}
        before = action_view(state, single)
        state = predict(state, single)
        _verified_probe(
            conn, single, before, action_view(state, single), deadline, settle_time=None,
        )
        progress.verified += 1


def _verified_probe(conn, action, before, after, deadline, settle_time=1.5):
    settle = deadline if settle_time is None else min(deadline, time.monotonic() + settle_time)
    while (remaining := settle - time.monotonic()) > 0:
        view = _command(conn, "probe", action, timeout=min(remaining, 6))["view"]
        if view == after:
            return
        if view != before:
            fields = ", ".join(key for key in after if after[key] != view.get(key))
            raise RuntimeError(f"Readback differs in {action['kind']} ({fields})")
        time.sleep(min(0.05, max(0, settle - time.monotonic())))
    raise RuntimeError(f"Organization timed out waiting for {action['kind']} readback")


def _playlist_headers_image(window):
    from PIL import ImageGrab

    from fl_studio_mcp.utils.arrangement_windows import _playlist

    window.require_foreground()
    left, top, right, bottom = window.rect(_playlist(window))
    bounds = (left, top, min(right, left + 400), bottom)
    return ImageGrab.grab(bbox=bounds, all_screens=True).tobytes()


def _wait_playlist_still(window, deadline, before, start_wait=0.6, interval=0.12, timeout=3.0):
    """Wait for FL to start and finish its smooth scroll of the track headers.

    The scroll starts a few frames after the command, so first wait for the
    view to differ from ``before`` (it may not move at all), then for two
    identical frames in a row.
    """
    started = time.monotonic()
    stop = min(deadline, started + timeout)
    previous = before
    moved = False
    while time.monotonic() < stop:
        time.sleep(interval)
        current = _playlist_headers_image(window)
        moved = moved or current != before
        if current == previous and (moved or time.monotonic() - started >= start_wait):
            return
        previous = current
    raise RuntimeError("The Playlist kept scrolling after it was prepared")


def _move_playlist(conn, state, action, window, deadline, durations, progress):
    source, destination = action["source"], action["destination"]
    direction = -1 if source > destination else 1
    while source != destination:
        steps = min(abs(destination - source), 16)
        while True:
            if time.monotonic() >= deadline:
                raise RuntimeError("Organization timed out before locating Playlist headers")
            segment = {
                **action, "source": source,
                "destination": source + direction * steps, "steps": steps,
            }
            before = action_view(state, segment)
            params = {**segment, "before": before}
            _check_input_project(conn)
            window.activate()
            before = _playlist_headers_image(window)
            _command(conn, "prepare", {**params, "scroll_end": True})
            time.sleep(0.1)
            _command(conn, "prepare", params)
            _wait_playlist_still(window, deadline, before)
            try:
                hwnd, bounds, points = _locate_playlist(window, state, segment)
                break
            except _UnreadablePlaylistHeaders:
                if steps == 1:
                    raise
                steps //= 2
        window.activate()
        if window.rect(hwnd) != bounds:
            raise RuntimeError("The Playlist window moved during track recognition")
        _command(conn, "ready", params)
        if time.monotonic() >= deadline:
            raise RuntimeError("Organization timed out before issuing native input")
        window.require_foreground()
        _send_playlist_wheels(
            conn, state, segment, window, deadline, durations, points, hwnd, progress,
        )
        source = segment["destination"]
        if source != destination:
            state = predict(state, segment)
            _verified_probe(conn, segment, before, action_view(state, segment), deadline)


def _advance_mixer(conn, state, action, deadline, progress):
    source, destination = action["source"], action["destination"]
    direction = 1 if destination > source else -1
    witness = {"project": state["project"], "session": state["session"], "direction": direction}
    for index in range(source + direction, destination + direction, direction):
        settle = min(deadline, time.monotonic() + 1.5)
        while time.monotonic() < settle:
            if index != destination:
                progress.issued = abs(index - source) + 1
            status = _command(conn, "stepMixer", {
                **witness, "source": index, "advance": index != destination,
            })
            if status["status"] == "ready":
                break
            time.sleep(0.02)
        else:
            raise RuntimeError("Mixer did not acknowledge a relocation command")


def _issue(conn, state, action, window, deadline, durations, progress):
    params = {**action, "before": action_view(state, action)}
    if action["mechanism"] == "d":
        if action["kind"] == "playlist":
            _move_playlist(conn, state, action, window, deadline, durations, progress)
        else:
            window.activate()
            _command(conn, "prepare", params)
            _command(conn, "ready", params)
            if time.monotonic() >= deadline:
                raise RuntimeError("Organization timed out before issuing native input")
            window.activate()
            _move_channels(conn, state, action, window, deadline, durations, progress)
    else:
        if action["mechanism"] == "b":
            _command(conn, "prepare", params)
            if time.monotonic() >= deadline:
                raise RuntimeError("Organization timed out before issuing the FL move")
        if action["action"] == "move":
            progress.issued = 1 if action["mechanism"] == "b" else action["steps"]
        _command(conn, action["action"], params)
        if action["mechanism"] == "b":
            _advance_mixer(conn, state, action, deadline, progress)


def _position_map(state):
    return {
        kind: {row["id"]: row["index"] for row in rows}
        for kind, rows in state.items()
        if kind in KINDS
    }


def _move_prefix(action, steps):
    source = action["source"]
    direction = 1 if action["destination"] > source else -1
    return {**action, "destination": source + direction * steps, "steps": steps}


def _confirmed_prefix(conn, state, action, progress, current):
    if not action or action["action"] != "move" or not progress.issued:
        return state, None, action
    steps = progress.verified
    if progress.issued > steps:
        try:
            observed = (
                action_view(current, action) if current is not None
                else _command(conn, "probe", action)["view"]
            )
        except (RuntimeError, ValueError, OSError):
            observed = None
        if observed is not None:
            matches = [
                n for n in range(steps, progress.issued + 1)
                if action_view(predict(state, _move_prefix(action, n)) if n else state, action)
                == observed
            ]
            if len(matches) == 1:
                steps = matches[0]
    if not steps:
        return state, None, action
    verified = _move_prefix(action, steps)
    state = predict(state, verified)
    if steps == action["steps"]:
        return state, verified, None
    remaining = {
        **action, "source": verified["destination"], "steps": action["steps"] - steps,
    }
    return state, {**verified, "partial": True}, remaining


def _apply(conn, plan, dry_run, timeout, window=None):
    started = time.monotonic()
    deadline = started + timeout
    actual = _inventory(conn)
    expected = with_ids(actual)
    try:
        actions, final = compile_plan(expected, plan)
    except ValueError as exc:
        return {"success": False, "error": str(exc), "current_state": expected}
    if dry_run:
        return {
            "success": True, "dry_run": True, "actions": actions,
            "predicted_state": final,
        }

    completed = []
    pending = None
    durations = {"channels": 0.0, "playlist": 0.0}
    final_read = None
    progress = _MoveProgress()
    try:
        for pending in actions:
            progress = _MoveProgress()
            if time.monotonic() >= deadline:
                raise RuntimeError("Organization timed out before the next action")
            _check_input_project(conn)
            upcoming = predict(expected, pending)
            before = action_view(expected, pending)
            after = action_view(upcoming, pending)
            _issue(conn, expected, pending, window, deadline, durations, progress)
            _verified_probe(conn, pending, before, after, deadline)
            expected = upcoming
            completed.append(pending)
            pending = None
        final_read = _inventory(conn) if completed else actual
        mismatch = differences(expected, final_read)
        if mismatch:
            raise RuntimeError("Final inventory differs in " + ", ".join(mismatch))
    except (RuntimeError, ValueError, OSError) as exc:
        current_error = None
        try:
            current = with_ids(final_read if final_read is not None else _inventory(conn))
        except (RuntimeError, ValueError, OSError) as read_error:
            current = None
            current_error = str(read_error)
        expected, prefix, pending = _confirmed_prefix(conn, expected, pending, progress, current)
        if prefix is not None:
            completed.append(prefix)
        return {
            "success": False, "error": str(exc), "completed": completed,
            "unverified_action": pending, "current_state": current,
            "current_state_error": current_error,
            "last_verified_positions": _position_map(expected),
            "desktop_input_seconds": {kind: round(t, 3) for kind, t in durations.items()},
            "elapsed_seconds": round(time.monotonic() - started, 3),
        }
    return {
        "success": True, "dry_run": False, "completed": completed,
        "current_state": with_ids(final_read), "positions": _position_map(expected),
        "desktop_input_seconds": {kind: round(t, 3) for kind, t in durations.items()},
        "elapsed_seconds": round(time.monotonic() - started, 3),
    }


def register_organization_tools(mcp):
    @mcp.tool()
    def fl_get_organization_inventory() -> dict:
        """Read ordered channels, used patterns, active Playlist lanes, Mixer and routing.

        Use revision and row ids to build an organization plan. Colors are packed
        24-bit FL integers. Routes list active sends, including zero-level sidechains.
        """
        from fl_studio_mcp.utils.windows_ui import FLWindows

        conn = get_connection()
        try:
            with conn.transaction():
                if sys.platform != "win32":
                    return {"success": True, **with_ids(_inventory(conn))}
                with FLWindows(activate=False) as window:
                    state = _inventory(_ProjectConnection(conn, window))
                return {"success": True, **with_ids(state)}
        except (RuntimeError, ValueError, OSError) as exc:
            return {"success": False, "error": str(exc)}

    @mcp.tool()
    def fl_apply_organization_plan(
        plan: dict, dry_run: bool = True, timeout: float = 120,
    ) -> dict:
        """Preview or apply one guarded project organization plan.

        Pass the inventory revision and optional channels, patterns, playlist and
        mixer sections. Each section accepts order (a permutation of the listed
        ids among their existing slots) and edits (id -> {name and/or color}).
        Applying stops on the first failed readback and returns the completed
        actions, including any verified move prefix, and the current inventory or
        its read error. Use a fresh inventory after any failure.

        Execution requires a named .flp with a distinguishable caption on the
        FL Studio Windows desktop. Native fallbacks may focus FL Studio. Keep FL
        untouched during use.
        Mixer readback may miss a swap between identically named tracks with
        symmetric routing and plugin differences only in unsampled parameters.
        Pattern permutations that cross unused slots are rejected in preflight.
        """
        if not 1 <= timeout <= 900:
            return {"success": False, "error": "timeout must be between 1 and 900 seconds"}
        from fl_studio_mcp.utils.windows_ui import FLWindows

        conn = get_connection()
        try:
            with conn.transaction():
                if sys.platform != "win32":
                    if dry_run:
                        return _apply(conn, plan, dry_run, timeout)
                    raise RuntimeError("Applying a plan requires the FL Studio Windows desktop")
                with FLWindows(activate=False) as window:
                    return _apply(_ProjectConnection(conn, window), plan, dry_run, timeout, window)
        except (RuntimeError, ValueError, OSError) as exc:
            return {
                "success": False, "error": str(exc), "completed": [],
                "current_state": None, "current_state_error": str(exc),
            }

    @mcp.tool()
    def fl_delete_mixer_track(track: int, expected_name: str, confirm: bool = False) -> dict:
        """Delete one unused Mixer insert through its FL track menu; later inserts shift down.

        Refuses inserts that a channel is routed to or another insert sends to.
        Without confirm, opens the track menu, reads its items and closes it.
        With confirm, chooses Delete and verifies the whole Mixer, channel targets
        and routes against the predicted shift. Uses background window messages:
        FL may stay behind other windows but must not be minimized. Delete
        several inserts from the highest index down.
        """
        if sys.platform != "win32":
            return {"success": False, "error": "Requires the FL Studio Windows desktop"}
        from fl_studio_mcp.utils.mixer_tracks import delete_mixer_track

        try:
            return {"success": True, **delete_mixer_track(
                get_connection(), track, expected_name, confirm,
            )}
        except (RuntimeError, ValueError, OSError) as exc:
            return {"success": False, "error": str(exc)}
