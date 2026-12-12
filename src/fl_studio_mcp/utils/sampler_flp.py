"""Assemble a fresh Sampler FLP using validated FL factory event layouts.

This is a writer for two known template revisions. Arbitrary user projects
are never templates. The read-only snapshot adapter remains independent.
"""

from __future__ import annotations

import hashlib
import ntpath
import struct
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

import flpkit
from flpkit.codec import Stream, Target, chunks, frame_event
from flpkit.formats.automation import AutomationFormat, FlpAutomationPoint
from flpkit.formats.notes import NOTE_FLAGS_DEFAULT, NOTE_STRUCT
from flpkit.formats.playlist import RECORD_HEAD

from fl_studio_mcp.tools.sampler_project import Channel, Layer, SamplerPlan, StereoEnhancer
from fl_studio_mcp.utils.project_files_windows import _publish_file, inspect_wav

# FL 2026 ships these factory projects with a 24.2.99 file header, 80-byte
# Playlist records, 32 mixer entries per strip and a dedicated preview strip.
_BASIC = "c8a7a05cf39dcf8489a9cd67e31024602fe0dd910fcb941d52ca27ddb35c907f"
_SFX = "78b9033e8db9156c09c9f715c0b3cfda395b954b2663f52ba3987fa4f03113c8"
_MIX = struct.Struct("<IBBHi")
_MIX_BYTES = 32 * _MIX.size
_PRESETS = {
    "echo": (
        "Fruity Delay 2",
        "Default (send)",
        "f3ddde6e56ab58a17a3ad58f7f8d6774b0a83ddf2d0e71ed7fe7d37f9a9bf555",
    ),
    "stereo_enhancer": (
        "Fruity Stereo Enhancer",
        "Default",
        "1bc4781264331e3645a37823b51f6f7c95da1d6cda3f269fb2e985bb41ab7272",
    ),
    "clipper": (
        "Fruity Soft Clipper",
        "Default",
        "5a1b0687978c235b0379396000fc4d70f6604692ca4aa14226e4ea5258ec21f8",
    ),
    "filter": (
        "Fruity Filter",
        "Default",
        "8ceb2c6c3b3e94be702e67c597104108ed44e031684552b4bd405a9a3bd468ee",
    ),
}


def _checked(path, expected):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError(f"Unrecognized FL factory template or preset: {path}")
    return data


def _read(data):
    _, raw = chunks(data)
    return [(n, bytes(raw[p : p + size])) for n, p, size in Stream(raw)]


def _frame(n, value):
    if isinstance(value, str):
        value = (value + "\0").encode("utf-16-le")
    if isinstance(value, int):
        value = value.to_bytes(1 << (n // 64), "little")
    return frame_event(n, value)


def _uint(data):
    return int.from_bytes(data, "little")


def _color(label):
    return _uint(bytes.fromhex(label.color))


def _digest(stream):
    h = hashlib.sha256()
    for block in iter(lambda: stream.read(1 << 20), b""):
        h.update(block)
    return h.hexdigest()


def _reserved(name):
    if hasattr(ntpath, "isreserved"):
        return ntpath.isreserved(name)
    return PureWindowsPath(name).is_reserved()


def _sources(plan, out):
    """Keep the WAV sources separate from names that are written into FLP events."""
    sources = {}
    digests = {}
    names = []
    package = out.suffix.lower() == ".zip"
    for channel in plan.channels:
        if isinstance(channel, Layer):
            continue
        path = Path(channel.path)
        if not path.is_absolute() or path.suffix.lower() != ".wav" or not path.is_file():
            raise ValueError(f"Expected an absolute existing WAV path: {path}")
        path = path.resolve(strict=True)
        if path.suffix.lower() != ".wav":
            raise ValueError(f"Expected a WAV file: {path}")
        if path not in digests:
            inspect_wav(path)
            with path.open("rb") as fp:
                digests[path] = _digest(fp)
        if channel.sha256 and digests[path] != channel.sha256.lower():
            raise ValueError(f"WAV SHA256 mismatch: {path}")
        if package:
            name = path.name
            # Zip readers and FL Studio on Windows compare asset names without case.
            if any(c in name for c in r'\/:*?"<>|') or _reserved(name):
                raise ValueError(f"Unsupported ZIP sample name: {name}")
        elif plan.sample_paths == "relative":
            try:
                name = str(PureWindowsPath(path.relative_to(out.parent.resolve())))
            except ValueError as exc:
                raise ValueError(f"WAV is outside the FLP directory: {path}") from exc
        else:
            name = str(path)
        key = name.casefold()
        if key in sources and sources[key][1] != path:
            raise ValueError(f"Duplicate sample name for different WAV files: {name}")
        sources[key] = (name, path, digests[path])
        names.append(name)
    return names, list(sources.values())


def _bundle(path, flp, sources):
    with ZipFile(path, "x", compression=ZIP_DEFLATED, compresslevel=4) as package:
        package.write(flp, flp.name)
        for name, source, _ in sources:
            package.write(source, name)
    try:
        with ZipFile(path) as package:
            if package.read(flp.name) != flp.read_bytes():
                raise RuntimeError("Zipped project differs from the verified FLP")
            for name, _, expected in sources:
                with package.open(name) as stream:
                    if _digest(stream) != expected:
                        raise RuntimeError(f"Sample changed during packaging: {name}")
    except BadZipFile as exc:
        raise RuntimeError("Could not verify the completed FL Studio package") from exc


class _Factory:
    def __init__(self, directory, plan):
        self.directory = directory / "Data"
        templates = self.directory / "Templates"
        self.basic = _read(_checked(templates / "Minimal/Basic/Basic.flp", _BASIC))
        sfx_data = _checked(templates / "Utility/SFX transitions/SFX transitions.flp", _SFX)
        sfx = _read(sfx_data)
        self.ids = [n for n, _ in self.basic]
        a, b = [i for i, n in enumerate(self.ids) if n == 64][:2]
        self.sampler = self.basic[a:b]
        indices = [i for i, (n, _) in enumerate(sfx) if n == 64]
        self.automation = sfx[indices[5] : indices[6]]
        self.auto_format = AutomationFormat()
        self.auto_format.locate(Stream(chunks(sfx_data)[1]), Target(channel=5))
        self.link = next(d for n, d in sfx if n == 227 and _uint(d[2:4]) == 5)
        playlist = next(d for n, d in sfx if n == 233)
        records = [playlist[i : i + 80] for i in range(0, len(playlist), 80)]
        self.pattern_clip = next(r for r in records if _uint(r[6:8]) > 20480)
        self.auto_clip = next(r for r in records if _uint(r[6:8]) == 5)
        self.fx = {}
        for i, (n, name) in enumerate(sfx):
            if n != 201 or name.decode("utf-16-le").rstrip("\0") not in (
                "Fruity Reeverb 2",
                "Fruity Limiter",
            ):
                continue
            self.wrapper = sfx[i + 1][1]
            plugin = name.decode("utf-16-le").rstrip("\0")
            state = sfx[i + 5][1]
            if plugin == "Fruity Reeverb 2":
                # Wet-only returns. Values are the native tenths of a second.
                for key, size, decay, pre in (
                    ("room", 40, 8, 6),
                    ("hall", 78, 26, 19),
                    ("cloud", 94, 49, 36),
                ):
                    blob = bytearray(state)
                    struct.pack_into("<5i", blob, 8, 28, pre, size, 100, decay)
                    struct.pack_into("<3i", blob, 44, 0, 64, 128)
                    self.fx[key] = (plugin, bytes(blob))
            else:
                # Neutral gain and a small margin at the ceiling.
                blob = bytearray(state)
                struct.pack_into("<3i", blob, 4, 1000, 905, 1000)
                self.fx["limiter"] = (plugin, bytes(blob))
        effects = {f for m in plan.mixer for f in m.effects}
        for effect in effects - self.fx.keys():
            filt = effect in ("lowpass", "highpass")
            key = effect.kind if isinstance(effect, StereoEnhancer) else effect
            name, preset, sha = _PRESETS["filter" if filt else key]
            path = self.directory / "Patches/Plugin presets/Effects" / name / (preset + ".fst")
            blob = bytearray(next(d for n, d in _read(_checked(path, sha)) if n == 213))
            if isinstance(effect, StereoEnhancer):
                # Preserve the factory pan, gain and polarity. This order is
                # significant for true stereo instruments and phase offsets.
                struct.pack_into(
                    "<iii", blob, 8, effect.separation, effect.phase_offset, effect.separation_first
                )
            elif filt:
                high = effect == "highpass"
                struct.pack_into(
                    "<5i",
                    blob,
                    4,
                    0 if high else 1024,
                    48,
                    0 if high else 1024,
                    0,
                    1024 if high else 0,
                )
            self.fx[effect] = (name, bytes(blob))


def _patterns(plan):
    for number, pattern in enumerate(plan.patterns, 1):
        yield 65, number
        notes = bytearray()
        for note in sorted(pattern.notes, key=lambda x: x.time):
            flags = NOTE_FLAGS_DEFAULT | (8 if note.slide else 0)
            notes.extend(
                NOTE_STRUCT.pack(
                    note.time,
                    flags,
                    note.channel,
                    note.length,
                    note.key,
                    0,
                    note.fine,
                    0,
                    64,
                    0,
                    note.pan,
                    note.velocity,
                    128,
                    128,
                )
            )
        yield 224, bytes(notes)


def _links(plan, factory):
    for number, lane in enumerate(plan.automation, len(plan.channels)):
        for index in lane.indices:
            param, target = 0, index
            if lane.target == "mixer_volume":
                param, target = 0x1FC0, 0x7000 + index * 64
            if lane.target == "filter_cutoff":
                slot = next(
                    i
                    for i, f in enumerate(plan.mixer[index].effects)
                    if f in ("lowpass", "highpass")
                )
                param, target = 0x8000, 0x7000 + index * 64 + slot
            data = bytearray(factory.link)
            struct.pack_into("<H", data, 2, number)
            struct.pack_into("<HH", data, 8, param, target)
            yield 227, bytes(data)


def _channels(plan, factory, groups, sample_names):
    samples = iter(sample_names)
    for i, channel in enumerate(plan.channels):
        layer = isinstance(channel, Layer)
        wav = None if layer else next(samples)
        env = 0
        for n, value in factory.sampler:
            if layer:
                if n == 21:
                    value = 3  # Native Layer channel type
                elif n == 50:
                    for child in channel.children:
                        yield 94, child
                elif n in (132, 196):
                    continue  # No Sampler cut group or WAV reference
            elif n == 215 and channel.key_region:
                region = channel.key_region
                value = value[:68] + struct.pack("<II", region.low, region.high) + value[76:]
            if n == 64:
                value = i
            elif n == 203:
                value = channel.name
            elif n == 128:
                value = _color(channel)
            elif n == 41:
                value = 1
            elif n == 104:
                value = 0 if layer else channel.insert
            elif n == 219:
                level = 12800 if layer else round(12800 * channel.volume)
                value = value[:4] + struct.pack("<I", level) + value[8:]
            elif n == 145:
                value = groups.index(channel.group)
            elif n == 218:
                if env == 1 and not layer and channel.release is not None:
                    value = (
                        value[:4]
                        + struct.pack("<7i", 1, 100, 100, 100, 100, 128, channel.release)
                        + value[32:]
                    )
                env += 1
            elif n == 143:
                value = 10 if layer else 3  # Samplers keep their original speed
            elif n == 196:
                value = wav
            yield n, value
        if not layer:
            yield 135, channel.root
        # Pattern names live after the first channel, separate from the note blocks.
        if not i:
            for j, p in enumerate(plan.patterns, 1):
                yield from (
                    (65, j),
                    (193, p.name),
                    (150, _color(p)),
                    (157, 0xFFFFFFFF),
                    (158, 0xFFFFFFFF),
                    (164, 0),
                )
    for i, lane in enumerate(plan.automation, len(plan.channels)):
        for n, value in factory.automation:
            if n == 64:
                value = i
            elif n == 203:
                value = lane.name
            elif n == 128:
                value = _color(lane)
            elif n == 145:
                value = groups.index("Automation")
            elif n == 234:
                points = [FlpAutomationPoint(p.time / plan.ppq, p.value, 0) for p in lane.points]
                value = factory.auto_format.encode(points, plan.ppq)
            yield n, value


def _clip_map(plan):
    clips = [(c.start, c.track, 20480 + c.pattern, c.length) for c in plan.clips]
    for i, a in enumerate(plan.automation, len(plan.channels)):
        clips.extend((start, a.track, i, a.points[-1].time) for start in a.starts)
    return sorted(clips)


def _playlist_row(raw, row):
    # The supported Basic template uses the 70-byte FL Track event. Keep its
    # mode, height lock, performance settings and all unused fields intact.
    if len(raw) != 70:
        raise ValueError("Unknown FL Playlist track layout")
    data = bytearray(raw)
    struct.pack_into("<I", data, 4, _color(row))
    struct.pack_into("<f", data, 13, row.height)
    data[46] = int(row.group_with_above)
    return bytes(data)


def _arrangement(plan, factory):
    ids, events = factory.ids, factory.basic
    track = 0
    for n, value in events[ids.index(99) : ids.index(103)]:
        if n == 233:
            data = bytearray()
            for uid, (start, line, item, length) in enumerate(_clip_map(plan), 1):
                template = factory.pattern_clip if item > 20480 else factory.auto_clip
                record = bytearray(template)
                RECORD_HEAD.pack_into(record, 0, start, 20480, item, length, 500 - line, 0)
                if item > 20480:
                    struct.pack_into("<II", record, 24, 0, length)
                struct.pack_into("<I", record, 32, uid)
                data.extend(record)
            yield 233, bytes(data)
            for marker in sorted(plan.markers, key=lambda m: m.time):
                yield from (
                    (148, marker.time),
                    (33, 4),
                    (34, 4),
                    (46, 0),
                    (45, 0),
                    (168, 0),
                    (101, 0),
                    (205, marker.name),
                )
            continue
        if n == 238:
            track = _uint(value[:4])
            if track <= len(plan.tracks):
                value = _playlist_row(value, plan.tracks[track - 1])
        if n == 43 and track <= len(plan.tracks):
            yield 43, 1
            yield 239, plan.tracks[track - 1].name
            continue
        yield n, value


def _mixer(plan, factory):
    ids, events = factory.ids, factory.basic
    flags = [i for i, n in enumerate(ids) if n == 42]
    end = ids.index(225)
    data = events[end][1]
    count = max(17, len(plan.mixer))  # Master and at least the original 16 inserts
    yield 103, count + 1
    levels = bytearray(data[: _MIX.size])
    for i in range(count):
        strip = plan.mixer[i] if i < len(plan.mixer) else None
        source = min(i, 1)
        if strip and i:
            yield 149, _color(strip)
            yield 42, 1
            yield 204, strip.name
        else:
            yield 42, 0
        for n, d in events[flags[source] + 1 : flags[source + 1]]:
            if n == 98 and strip and _uint(d) < len(strip.effects):
                slot = _uint(d)
                name, state = factory.fx[strip.effects[slot]]
                wrapper = struct.pack("<II", i, slot) + factory.wrapper[8:]
                yield from (
                    (201, name),
                    (212, wrapper),
                    (155, 0),
                    (128, _color(strip)),
                    (41, 0),
                    (213, state),
                )
            if n == 235 and strip and strip.sends:
                routes = bytearray(max(s.insert for s in strip.sends) + 1)
                routes[0] = 1
                for send in strip.sends:
                    routes[send.insert] = 1
                d = bytes(routes)
            yield n, d
        offset = _MIX.size + source * _MIX_BYTES
        for tag, param, group, address, knob in _MIX.iter_unpack(
            data[offset : offset + _MIX_BYTES]
        ):
            if strip and param == 192:
                knob = round(strip.level * 16000)
            levels.extend(_MIX.pack(tag, param, group, address + 64 * (i - source), knob))
        if strip:
            for send in sorted(strip.sends, key=lambda s: s.insert):
                levels.extend(
                    _MIX.pack(0, send.insert, 32, 0x7000 + i * 64, round(16000 * send.level))
                )
    # The last strip is FL's preview bus. Its address is independent of the count.
    yield from events[flags[-1] : end]
    levels.extend(data[-_MIX_BYTES:])
    yield 225, bytes(levels)
    yield from events[end + 1 :]


def _assemble(plan, factory, sample_names):
    groups = list(dict.fromkeys(c.group for c in plan.channels))
    if plan.automation and "Automation" not in groups:
        groups.append("Automation")
    for n, value in factory.basic[: factory.ids.index(64)]:
        if n == 9:
            value = 1  # Song mode
        elif n == 156:
            value = round(plan.bpm * 1000)
        elif n == 194:
            value = plan.title
        elif n == 231:
            for name in groups:
                yield 231, name
            continue
        yield n, value
        if n == 216:
            yield from _patterns(plan)
            yield from _links(plan, factory)
    yield from _channels(plan, factory, groups, sample_names)
    yield from _arrangement(plan, factory)
    yield from _mixer(plan, factory)


def _verify_effects(plan, events, factory):
    """Read each native mixer slot back, including its settings and routing ID."""
    expected = [
        (i, slot, *factory.fx[effect])
        for i, strip in enumerate(plan.mixer)
        for slot, effect in enumerate(strip.effects)
    ]
    actual = []
    mixer = False
    for index, (tag, raw) in enumerate(events):
        if tag == 103:
            mixer = True
        if not mixer or tag != 201:
            continue
        detail = events[index + 1 : index + 7]
        if [n for n, _ in detail] != [212, 155, 128, 41, 213, 98] or len(detail[0][1]) < 8:
            raise RuntimeError("Malformed mixer effect in FLP readback")
        insert, slot = struct.unpack_from("<II", detail[0][1])
        if _uint(detail[-1][1]) != slot:
            raise RuntimeError("Mixer wrapper and slot disagree in FLP readback")
        actual.append((insert, slot, raw.decode("utf-16-le").rstrip("\0"), detail[4][1]))
    if actual != expected:
        raise RuntimeError("Sampler FLP failed mixer effect readback")


def _verify_channels(plan, events, sample_names):
    """Check the channel that owns each WAV, key region and Layer link."""
    starts = [i for i, (tag, _) in enumerate(events) if tag == 64]
    if len(starts) != len(plan.channels) + len(plan.automation):
        raise RuntimeError("Unexpected channel count in FLP readback")
    starts.append(len(events))
    samples = iter(sample_names)
    for i, channel in enumerate(plan.channels):
        fields = {}
        for tag, raw in events[starts[i] : starts[i + 1]]:
            if tag in (64, 21, 104, 94, 135):
                fields.setdefault(tag, []).append(_uint(raw))
            elif tag == 196:
                fields.setdefault(tag, []).append(raw.decode("utf-16-le").rstrip("\0"))
            elif tag == 215:
                if len(raw) < 76:
                    raise RuntimeError("Truncated channel parameters in FLP readback")
                fields.setdefault(tag, []).append(struct.unpack_from("<II", raw, 68))
        expected = {64: [i], 21: [3], 104: [0], 215: [(0, 256)]}
        if isinstance(channel, Channel):
            region = channel.key_region
            expected[21] = [0]
            expected[104] = [channel.insert]
            expected[135] = [channel.root]
            expected[196] = [next(samples)]
            if region:
                expected[215] = [(region.low, region.high)]
        else:
            expected[94] = channel.children
        if fields != expected:
            raise RuntimeError(f"FLP failed instrument readback for {channel.name}")


def _verify_playlist_rows(plan, events):
    # Read the serialized IDs, labels and row settings, including empty
    # group headers. The flpkit playlist view describes clips only.
    track = 0
    seen = set()
    named = set()
    for n, raw in events:
        if n == 238:
            track = _uint(raw[:4])
            if not 1 <= track <= len(plan.tracks):
                continue
            row = plan.tracks[track - 1]
            if (
                track in seen
                or len(raw) != 70
                or raw[4:8] != bytes.fromhex(row.color) + b"\x00"
                or raw[13:17] != struct.pack("<f", row.height)
                or raw[46] != int(row.group_with_above)
            ):
                raise RuntimeError(f"Playlist row mismatch at track {track}")
            seen.add(track)
        elif n == 239 and 1 <= track <= len(plan.tracks):
            name = plan.tracks[track - 1].name
            if track in named or raw != (name + "\0").encode("utf-16le"):
                raise RuntimeError(f"Playlist label mismatch at track {track}")
            named.add(track)
    if len(seen) != len(plan.tracks) or seen != named:
        raise RuntimeError("Incomplete Playlist rows or labels")


def _verify(plan, path, sample_names, factory):
    # flpkit exposes only part of each note, so also check the slide and fine
    # pitch bytes, root keys, mixer assignments and instrument filenames.
    events = _read(path.read_bytes())
    _verify_effects(plan, events, factory)
    _verify_playlist_rows(plan, events)
    _verify_channels(plan, events, sample_names)
    note_blocks = [v for n, v in events if n == 224]
    if len(note_blocks) != len(plan.patterns):
        raise RuntimeError("Unexpected number of note blocks")
    for raw, pattern in zip(note_blocks, plan.patterns):
        got = [(bool(n[1] & 8), n[6]) for n in NOTE_STRUCT.iter_unpack(raw)]
        expected = [(n.slide, n.fine) for n in sorted(pattern.notes, key=lambda n: n.time)]
        if got != expected:
            raise RuntimeError(f"Slide or pitch mismatch in {pattern.name}")
    project = flpkit.read(path)
    clips = sorted(
        (c.position, c.track, 20480 + c.pattern if c.pattern else c.channel, c.length)
        for c in project.playlist
    )
    expected = [
        (i, n.channel, n.time, n.length, n.key, n.velocity, n.pan)
        for i, p in enumerate(plan.patterns, 1)
        for n in p.notes
    ]
    notes = [
        (n.pattern, n.channel, n.position, n.length, n.key, n.velocity, n.pan)
        for n in project.notes
    ]
    if (
        project.ppq != plan.ppq
        or project.tempo != round(plan.bpm * 1000) / 1000
        or [c.name for c in project.channels]
        != [c.name for c in [*plan.channels, *plan.automation]]
        or clips != _clip_map(plan)
        or sorted(notes) != sorted(expected)
    ):
        raise RuntimeError("Sampler FLP failed timing, channel, note or clip readback")
    for i, lane in enumerate(plan.automation, len(plan.channels)):
        got = [(round(p.position * plan.ppq), p.value) for p in project.channels[i].automation]
        if got != [(p.time, p.value) for p in lane.points]:
            raise RuntimeError(f"Failed to verify automation points for {lane.name}")
    return {
        "channels": len(project.channels),
        "layers": sum(isinstance(c, Layer) for c in plan.channels),
        "patterns": len(plan.patterns),
        "notes": len(notes),
        "playlist_clips": len(clips),
        "automation_lanes": len(plan.automation),
        "end_ticks": max(pos + length for pos, _, _, length in clips),
    }


def write_sampler_flp(plan: SamplerPlan, install: Path, out: Path):
    factory = _Factory(install, plan)
    names, sources = _sources(plan, out)
    data = b"".join(_frame(n, d) for n, d in _assemble(plan, factory, names))
    count = len(plan.channels) + len(plan.automation)
    header = b"FLhd" + struct.pack("<IHHH", 6, 0, count, plan.ppq)
    payload = header + b"FLdt" + struct.pack("<I", len(data)) + data
    package = out.suffix.lower() == ".zip"
    with TemporaryDirectory(dir=out.parent, prefix=".flp-check-") as temp:
        draft = Path(temp) / out.with_suffix(".flp").name
        draft.write_bytes(payload)
        result = _verify(plan, draft, names, factory)
        staged = draft
        if package:
            staged = Path(temp) / out.name
            _bundle(staged, draft, sources)
        with staged.open("rb") as fp:
            sha = _digest(fp)
        _publish_file(staged, out, overwrite=False)
    return {
        "success": True,
        "path": str(out),
        "sha256": sha,
        "flp_sha256": hashlib.sha256(payload).hexdigest(),
        "sample_paths": "bundled" if package else plan.sample_paths,
        "wav_files": len(sources),
        "verification": "offline_flpkit_readback",
        **result,
    }
