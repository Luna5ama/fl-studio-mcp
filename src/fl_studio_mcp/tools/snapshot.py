"""Hash-bound read-only FLP mapping. Never calls any binary writer."""

from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from dataclasses import asdict
from pathlib import Path

from fl_studio_mcp.utils.connection import get_connection
from fl_studio_mcp.utils.fl_paths import get_user_data_dir
from fl_studio_mcp.utils.project_files_windows import inspect_flp
from fl_studio_mcp.utils.windows_ui import FLWindows


def resolve_sample_path(value):
    token = "%FLStudioUserData%"
    if value.casefold().startswith(token.casefold()):
        value = str(get_user_data_dir()) + value[len(token):]
    if "%" in value:
        return None
    path = Path(value)
    return str(path.resolve()) if path.is_absolute() else None


def parse_snapshot(path, expected_sha256):
    import flpkit
    from flpkit.codec import FlpError, Stream, chunks
    from flpkit.formats.playlist import EVENT_PLAYLIST, PlaylistFormat

    path = Path(path).resolve(strict=True)
    if path.suffix.casefold() != ".flp":
        raise ValueError("Expected an existing .flp snapshot")
    data = path.read_bytes()
    actual = hashlib.sha256(data).hexdigest()
    if actual != expected_sha256.casefold():
        raise ValueError("Snapshot SHA256 mismatch")
    details = inspect_flp(path)
    if len(data) != 22 + int.from_bytes(data[18:22], "little"):
        raise ValueError("Snapshot has trailing or truncated FLdt data")
    project = flpkit.read(path)
    if hashlib.sha256(path.read_bytes()).hexdigest() != actual:
        raise RuntimeError("Snapshot changed while it was parsed")
    _, raw = chunks(data)
    stream = Stream(raw)
    sample_paths = {}
    pattern_names = {}
    current_pattern = None
    current_channel = None
    version = None
    playlist_format = PlaylistFormat()
    skipped_playlist_events = 0
    for channel, event, _, offset, size in stream.channel_events():
        payload = bytes(stream[offset:offset + size])
        if channel is not None:
            current_channel = channel
        if event == 236:  # first Mixer flags ends Channel Rack attribution
            current_channel = None
        if event == EVENT_PLAYLIST:
            # flpkit.read logs and skips undecodable events. Count the skipped
            # events through the same codec without attaching a global log handler.
            try:
                playlist_format.decode(payload, project.ppq)
            except FlpError:
                skipped_playlist_events += 1
        if event == 199:
            version = payload.decode("ascii").rstrip("\0")
        if current_channel is not None and event == 196:
            # flpkit 0.8.1 does not yet classify SampleFileName as channel-scoped.
            sample_paths[current_channel] = payload.decode("utf-16-le").rstrip("\0")
        if event == 65:
            current_pattern = int.from_bytes(payload, "little")
        elif event == 193 and current_pattern is not None:
            pattern_names[current_pattern] = payload.decode("utf-16-le").rstrip("\0")
    if version is None or not version.startswith("26."):
        raise ValueError("This snapshot adapter is validated only for FL 26 UTF-16 projects")
    channels = []
    for channel in project.channels:
        record = asdict(channel)
        source = sample_paths.get(channel.index)
        resolved = resolve_sample_path(source) if source else None
        record.update(sample_path=source, resolved_sample_path=resolved,
                      sample_exists=Path(resolved).is_file() if resolved else None)
        channels.append(record)
    if len(channels) != details["header_channel_count"]:
        raise RuntimeError("Parsed channel count disagrees with the FLP header")
    patterns = defaultdict(Counter)
    for note in project.notes:
        patterns[note.pattern][note.channel] += 1
    clips = []
    for number, clip in enumerate(project.playlist):
        if clip.length < 0 or clip.position < 0 or not 1 <= clip.track <= 500:
            raise RuntimeError("Invalid decoded clip bounds")
        if clip.channel is not None and clip.channel not in {c["index"] for c in channels}:
            raise RuntimeError("Clip references an unknown channel")
        clips.append({**asdict(clip), "snapshot_clip_index": number,
                      "end_ticks": clip.position + clip.length,
                      "pattern_channels": sorted(patterns.get(clip.pattern, {}))})
    return {
        "snapshot": {"path": str(path), "sha256": actual, "fl_version": version,
                     "parser": "flpkit " + flpkit.__version__, **details},
        "ppq": project.ppq, "quarter_bpm": project.tempo,
        "channels": channels, "clips": clips,
        "patterns": [{"index": index, "name": pattern_names.get(index),
                      "channel_note_counts": dict(counts), "note_count": sum(counts.values())}
                     for index, counts in sorted(patterns.items())],
        "notes": [asdict(note) for note in project.notes],
        "clip_count": len(clips), "note_count": len(project.notes),
        "skipped_playlist_events": skipped_playlist_events,
        "end_ticks": max((clip["end_ticks"] for clip in clips), default=0),
        "scope": "saved_snapshot_not_live_memory",
    }


def _command(connection, action, params=None):
    result = connection.send_command(action, params)
    if not result.get("success") or result.get("error"):
        raise RuntimeError(result.get("error", "FL rejected " + action))
    return result


def read_bound_snapshot(connection, path, expected_sha256, reference_paths, include_notes):
    path = Path(path).resolve(strict=True)
    if any(not Path(p).is_absolute() for p in reference_paths):
        raise ValueError("reference_paths must contain explicit absolute source paths")
    before = _command(connection, "system.getProjectSummary")
    if before["changed"] != 0:
        raise RuntimeError("Save the current memory project to a new snapshot before reading")
    with FLWindows(activate=False) as windows:
        title = windows.text(windows.root)
        pid = windows.process_id
        if not title.startswith(path.name + " - FL Studio"):
            raise RuntimeError("Snapshot basename does not match the current FL project")
    result = parse_snapshot(path, expected_sha256)
    live = _command(connection, "channels.getAll")["channels"]
    saved_identity = [(c["index"], c["name"]) for c in result["channels"]]
    if saved_identity != [(c["index"], c["name"]) for c in live]:
        raise RuntimeError("Snapshot channels do not match the live project's identities")
    tracks = _command(connection, "arrangement.getPlaylist", {"start_track": 1, "count": 500})
    result["live_channels"] = live
    result["live_playlist_tracks"] = tracks["tracks"]
    references = {str(Path(p).resolve()).casefold() for p in reference_paths}
    ref_indices = set()
    matched_paths = set()
    for channel in result["channels"]:
        value = channel["resolved_sample_path"]
        channel["is_reference_source"] = bool(value and value.casefold() in references)
        if channel["is_reference_source"]:
            ref_indices.add(channel["index"])
            matched_paths.add(value.casefold())
    if references - matched_paths:
        raise RuntimeError("Some requested reference paths were not found in channel sample events")
    muted_tracks = {t["index"] for t in tracks["tracks"] if t["muted"]}
    muted_channels = {c["index"] for c in live if c.get("is_muted")}
    result["reference_clip_checks"] = [
        {"snapshot_clip_index": c["snapshot_clip_index"], "channel": c["channel"],
         "track": c["track"], "channel_muted": c["channel"] in muted_channels,
         "track_muted": c["track"] in muted_tracks,
         "isolated": c["channel"] in muted_channels or c["track"] in muted_tracks}
        for c in result["clips"] if c["channel"] in ref_indices
    ]
    result["reference_channel_indices"] = sorted(ref_indices)
    result["reference_isolation_verified"] = bool(references) and all(
        check["isolated"] for check in result["reference_clip_checks"]
    )
    after = _command(connection, "system.getProjectSummary")
    if after["changed"] != 0 or before["channel_count"] != after["channel_count"]:
        raise RuntimeError("Live project changed during the snapshot read")
    with FLWindows(activate=False) as windows:
        if windows.process_id != pid or windows.text(windows.root) != title:
            raise RuntimeError("Live project identity changed during the snapshot read")
    if not include_notes:
        result.pop("notes")
    return {"success": True, **result, "live_binding": {
        "pid": pid, "project_window_title": title, "changed_before": 0, "changed_after": 0,
        "matched_channel_identities": len(live),
        "absolute_host_path_independently_available": False,
    }, "limitations": [
        "Clip/notes/sample mappings are from this hashed saved snapshot, not unsaved memory.",
        "Sample paths cover Sampler/Audio Clip events; private plugin samples remain opaque.",
        "Clip cut windows/fades/individual clip flags are not decoded here.",
    ]}


def register_snapshot_tools(mcp):
    @mcp.tool()
    def fl_read_project_snapshot(
        path: str, expected_sha256: str, reference_paths: list[str] | None = None,
        include_notes: bool = False,
    ) -> dict:
        """Read complete saved Playlist, channel samples and pattern/channel notes.

        Read-only FLP parsing; never edits binary files. Requires a SHA256-bound
        current clean snapshot, matching host basename and all live channel names.
        reference_paths must be explicit absolute source paths; checks every
        decoded reference audio clip against live channel/Playlist track mute.
        include_notes returns all snapshot notes in ticks and file velocity units.
        Snapshot identity is supplied path/hash plus guards, not a host full-path getter.
        """
        try:
            connection = get_connection()
            with connection.transaction():
                return read_bound_snapshot(
                    connection, path, expected_sha256, reference_paths or [], include_notes
                )
        except (OSError, ValueError, RuntimeError, ImportError) as exc:
            return {"success": False, "error": str(exc)}
