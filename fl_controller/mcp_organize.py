"""FL MIDI inventory and guarded organization primitives (embedded Python)."""
import hashlib
import json
import time

import channels
import general
import midi
import mixer
import patterns
import playlist
import plugins
import transport
import ui

_SESSION = time.monotonic_ns()
_WINDOWS = {"channels": midi.widChannelRack, "mixer": midi.widMixer, "playlist": midi.widPlaylist}
_FIELDS = {
    "channels": (channels, "Channel"),
    "mixer": (mixer, "Track"),
    "playlist": (playlist, "Track"),
    "patterns": (patterns, "Pattern"),
}


def _plugin(index, slot):
    if not plugins.isValid(index, slot, True):
        return None
    row = {
        "name": plugins.getPluginName(index, slot, 0, True),
        "parameter_count": plugins.getParamCount(index, slot, True),
    }
    if slot >= 0:
        row["display_name"] = plugins.getPluginName(index, slot, 1, True)
        if hasattr(mixer, "getPluginMixLevel"):
            row["mix"] = round(mixer.getPluginMixLevel(index, slot), 7)
        count = row["parameter_count"]
        row["parameter_witness"] = [
            round(plugins.getParamValue(p, index, slot, True), 7)
            for p in sorted({0, count // 2, count - 1}) if 0 <= p < count
        ]
    return row


def _channels(indices=None):
    return [
        {
            "index": i,
            "name": channels.getChannelName(i, True),
            "color": channels.getChannelColor(i, True) & 0xFFFFFF,
            "type": channels.getChannelType(i, True),
            "plugin": _plugin(i, -1),
            "target_mixer": channels.getTargetFxTrack(i, True),
            "muted": bool(channels.isChannelMuted(i, True)),
        }
        for i in range(channels.channelCount(True)) if indices is None or i in indices
    ]


def _patterns(indices=None):
    return [
        {
            "index": i,
            "name": patterns.getPatternName(i),
            "color": patterns.getPatternColor(i) & 0xFFFFFF,
            "length_steps": patterns.getPatternLength(i),
        }
        for i in range(1, patterns.patternMax() + 1)
        if (indices is None or i in indices) and not patterns.isPatternDefault(i)
    ]


def _playlist(indices=None):
    return [
        {
            "index": i,
            "name": playlist.getTrackName(i),
            "color": playlist.getTrackColor(i) & 0xFFFFFF,
            "muted": bool(playlist.isTrackMuted(i)),
            "mute_lock": bool(playlist.isTrackMuteLock(i)),
        }
        for i in range(1, playlist.trackCount() + 1) if indices is None or i in indices
    ]


def _mixer(indices=None):
    utility = mixer.trackCount() - 1
    rows = []
    for i in range(utility + 1):
        if indices is not None and i not in indices:
            continue
        row = {
            "index": i,
            "name": mixer.getTrackName(i),
            "color": mixer.getTrackColor(i) & 0xFFFFFF,
            "slots": [],
        }
        if i == utility:
            row["fixed"] = "utility"
        else:
            row.update(
                volume=round(mixer.getTrackVolume(i), 7),
                pan=round(mixer.getTrackPan(i), 7),
                stereo_separation=round(mixer.getTrackStereoSep(i), 7),
                muted=bool(mixer.isTrackMuted(i)),
                slots_enabled=bool(mixer.isTrackSlotsEnabled(i)),
                slots=[
                    {"index": slot, **plugin}
                    for slot in range(10) if (plugin := _plugin(i, slot)) is not None
                ],
            )
            if i == 0:
                row["fixed"] = "master"
        rows.append(row)
    return rows


def _routes(indices=None):
    count = mixer.trackCount() - 1
    if indices is None:
        indices = range(count)
    return [
        {
            "source_track": source,
            "destination_track": target,
            "enabled": True,
            "level": level,
            "sidechain_only": level == 0.0,
        }
        for source in range(1, count)
        for target in (range(count) if source in indices else indices)
        if source != target and mixer.getRouteSendActive(source, target)
        for level in (round(float(mixer.getRouteToLevel(source, target)), 7),)
    ]


def _project():
    return {
        "title": general.getProjectTitle(),
        "author": general.getProjectAuthor(),
        "genre": general.getProjectGenre(),
    }


def _reorder():
    return {
        "patterns": "a" if hasattr(patterns, "movePattern") else None,
        "channels": "d",
        "mixer": "b" if hasattr(ui, "moveJog") else None,
        "playlist": None if playlist.getPerformanceModeState() else "d",
    }


def _inventory():
    if general.getVersion() < 45:
        raise RuntimeError("Project organization requires FL MIDI scripting API 45 or newer")
    result = {
        "project": _project(),
        "session": _SESSION,
        "channels": _channels(),
        "patterns": _patterns(),
        "playlist": _playlist(),
        "mixer": _mixer(),
        "routes": _routes(),
        "playlist_clip_readback": "unavailable",
        "reorder": _reorder(),
    }
    revision = json.dumps(
        [_SESSION, general.getUndoHistoryPos(), result],
        ensure_ascii=False, separators=(",", ":"), sort_keys=True,
    )
    result["revision"] = hashlib.sha256(revision.encode("utf-8")).hexdigest()
    return result


def _guard():
    if transport.isPlaying() or transport.isRecording():
        raise RuntimeError("Stop playback and recording before organizing the project")
    if ui.isInPopupMenu() or not general.safeToEdit():
        raise RuntimeError("Close FL Studio menus and dialogs before organizing the project")


def _indices(params):
    action = params.get("action")
    if action == "set":
        index = params.get("index")
        if type(index) is int and index >= 0:
            return range(index, index + 1)
    elif action == "move":
        source, destination, steps = (params.get(k) for k in ("source", "destination", "steps"))
        if (
            all(type(value) is int for value in (source, destination, steps))
            and min(source, destination) >= 0 and abs(source - destination) == steps > 0
        ):
            return range(min(source, destination), max(source, destination) + 1)
    raise ValueError("Invalid organization indices or action")


def _view(kind, params, indices):
    readers = {"channels": _channels, "patterns": _patterns,
               "playlist": _playlist, "mixer": _mixer}
    view = {"project": _project(), "session": _SESSION, "rows": readers[kind](indices)}
    if kind == "mixer" and params["action"] == "move":
        # Bound the edge queries to the real insert matrix.
        view["routes"] = _routes(range(indices.start, min(indices.stop, mixer.trackCount() - 1)))
        view["channel_targets"] = [
            [i, channels.getTargetFxTrack(i, True)] for i in range(channels.channelCount(True))
        ]
    return view


def _metadata(kind, params):
    index = params.get("index")
    field, value = params.get("field"), params.get("value")
    if field == "name":
        if (
            not isinstance(value, str) or not value.strip() or len(value) > 128
            or any(ord(char) < 32 for char in value)
        ):
            raise ValueError("Invalid organization name")
    elif field != "color" or type(value) is not int or not 0 <= value <= 0xFFFFFF:
        raise ValueError("Invalid organization color")
    module, stem = _FIELDS[kind]
    setter = getattr(module, "set" + stem + field.title())
    setter(index, value, True) if kind == "channels" else setter(index, value)


def _prepare(kind, source, destination, scroll_end=False):
    window = _WINDOWS[kind]
    ui.showWindow(window)
    ui.setFocused(window)
    if kind == "channels":
        channels.selectOneChannel(source, True)
    elif kind == "mixer":
        mixer.deselectAll()
        mixer.setActiveTrack(source)
    else:
        # Scroll through FL so the fallback does not depend on caller coordinates.
        # scrollWindow only scrolls a track into view, and a second call in the
        # same tick sees the old position. The caller scrolls past the end in
        # one command so scrolling back up in the next leaves the interval's
        # first row at the top.
        if scroll_end:
            ui.scrollWindow(window, playlist.trackCount())
        else:
            ui.scrollWindow(window, max(1, min(destination, source) - 1))


def _ready(kind, source, destination):
    if not ui.getFocused(_WINDOWS[kind]):
        raise RuntimeError("The expected FL Studio editor is not focused")
    if kind == "channels":
        visible = [channels.getChannelIndex(i) for i in range(channels.channelCount())]
        if not set(range(min(source, destination), max(source, destination) + 1)).issubset(visible):
            raise RuntimeError("Show all affected Channel Rack rows in the active group")
        if channels.channelNumber(True) != source:
            raise RuntimeError("Channel Rack selection did not match the move source")
    elif kind == "mixer" and mixer.trackNumber() != source:
        raise RuntimeError("Mixer selection did not match the move source")
    return {"status": "ready"}


def _select_mixer(params):
    """Show the Mixer and select one named insert so its strip scrolls into view."""
    _guard()
    track = params.get("track")
    if type(track) is not int or not 1 <= track < mixer.trackCount() - 1:
        raise ValueError("Expected a real Mixer insert")
    if mixer.getTrackName(track) != params.get("name"):
        raise RuntimeError("Mixer insert name changed")
    if params.get("session") != _SESSION or params.get("project") != _project():
        raise RuntimeError("FL project changed before the Mixer menu")
    ui.showWindow(midi.widMixer)
    ui.setFocused(midi.widMixer)
    mixer.deselectAll()
    mixer.setActiveTrack(track)
    return {"status": "selected"}


def dispatch(action, params):
    if not action.startswith("organize."):
        return None
    command = action.removeprefix("organize.")
    if command == "inventory":
        return {"state": _inventory()}
    if command == "selectMixer":
        return _select_mixer(params)
    if command == "stepMixer":
        _guard()
        source, direction = params.get("source"), params.get("direction")
        if (
            type(source) is not int or type(direction) is not int
            or direction not in (-1, 1) or not 1 <= source < mixer.trackCount() - 1
        ):
            raise ValueError("Expected a real Mixer insert and a one-step direction")
        if params.get("session") != _SESSION or params.get("project") != _project():
            raise RuntimeError("FL project changed during the Mixer move")
        if not ui.getFocused(midi.widMixer):
            raise RuntimeError("Mixer lost focus during the move")
        selected = mixer.trackNumber()
        if selected == source - direction:
            return {"status": "waiting"}
        if selected != source:
            raise RuntimeError("Mixer command moved an unexpected selection")
        if params.get("advance") is True:
            _ready("mixer", source, source + direction)
            if not 1 <= source + direction < mixer.trackCount() - 1:
                raise ValueError("Mixer command must stay in the insert range")
            ui.moveJog(direction)
        return {"status": "ready"}
    kind = params.get("kind")
    if kind not in _FIELDS:
        raise ValueError("Unknown organization category")
    indices = _indices(params)
    if command == "probe":
        return {"view": _view(kind, params, indices)}
    _guard()
    if command == "prepare":
        witness = params.get("before", {})
        if params["action"] != "move" or _reorder()[kind] not in ("b", "d"):
            raise ValueError("Unavailable organization move for this category")
        if kind == "channels":
            lower, upper = 0, channels.channelCount(True)
        elif kind == "playlist":
            lower, upper = 1, playlist.trackCount() + 1
        else:
            lower, upper = 1, mixer.trackCount() - 1
        if indices.start < lower or indices.stop > upper:
            raise ValueError("Organization interval is outside the movable inventory")
        if witness.get("session") != _SESSION or witness.get("project") != _project():
            raise RuntimeError("FL project changed before the action")
        _prepare(kind, params["source"], params["destination"], params.get("scroll_end") is True)
        return {"status": "prepared"}
    before = _view(kind, params, indices)
    if before != params.get("before"):
        raise RuntimeError("FL organization targets changed before the action")
    rows = before["rows"]
    if len(rows) != len(indices) or any(row.get("fixed") == "utility" for row in rows):
        raise ValueError("Organization targets are outside the movable inventory")
    if command == "set":
        _metadata(kind, params)
    elif command in ("move", "ready"):
        if any(row.get("fixed") for row in rows):
            raise ValueError("Expected a movable interval")
        source_index, destination_index = params["source"], params["destination"]
        direction = -1 if source_index > destination_index else 1
        path = _reorder()[kind]
        if command == "move" and path == "a":
            patterns.jumpToPattern(source_index)
            patterns.deselectAll()
            patterns.selectPattern(source_index, 1, 0)
            if patterns.patternNumber() != source_index or not patterns.isPatternSelected(
                source_index
            ):
                raise RuntimeError("Pattern selection did not match the move source")
            # FL 2026 API 45 moves toward the lower index for -1.
            for _ in range(params["steps"]):
                patterns.movePattern(direction)
        elif command == "move" and path == "b":
            _ready(kind, source_index, destination_index)
            ui.moveJog(direction)
        elif command == "ready" and path == "d":
            return _ready(kind, source_index, destination_index)
        else:
            raise ValueError("Unavailable organization move for this category")
    else:
        raise ValueError("Unknown organization command")
    return {"status": "issued"}
