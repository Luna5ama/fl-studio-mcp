"""Saved snapshot parsing must keep full clip coverage, identities and hash guards."""

import hashlib
import struct

import pytest

from fl_studio_mcp.tools.snapshot import parse_snapshot


def snapshot_bytes():
    from flpkit.codec import frame_event

    events = []

    def event(code, payload):
        events.append(frame_event(code, payload))

    def text(code, value):
        event(code, (value + "\0").encode("utf-16-le"))

    event(199, b"26.1.7.5654\0")
    event(172, b"\1")
    event(65, struct.pack("<H", 2))
    text(193, "Kick")
    event(224, struct.pack("<IHHIHHBBBBBBBB", 0, 0x4000, 1, 96, 60, 0,
                           120, 0, 64, 0, 64, 96, 128, 128))
    for index, name in enumerate(("Sampler", "Synth", "Reference")):
        event(64, struct.pack("<H", index))
        event(21, bytes([4 if index == 2 else 0]))
        text(203, name)
        if index == 2:
            text(196, "C:\\audio\\reference.wav")
    event(99, struct.pack("<H", 0))
    event(233, struct.pack("<IHHIHH", 384, 20480, 2, 768, 499, 0) + bytes(72))
    data = b"".join(events)
    return (b"FLhd" + struct.pack("<IHHH", 6, 0, 3, 96)
            + b"FLdt" + struct.pack("<I", len(data)) + data)


def test_sample_path_and_complete_clip_mapping(tmp_path):
    path = tmp_path / "fixture.flp"
    data = snapshot_bytes()
    path.write_bytes(data)
    result = parse_snapshot(path, hashlib.sha256(data).hexdigest())
    assert result["scope"] == "saved_snapshot_not_live_memory"
    assert result["channels"][2]["sample_path"] == "C:\\audio\\reference.wav"
    assert result["clips"][0]["channel"] == 2
    assert result["clips"][0]["end_ticks"] == 1152
    assert result["clip_count"] == result["note_count"] == 1
    assert result["notes"][0]["pattern"] == 2
    assert result["notes"][0]["channel"] == 1
    assert path.read_bytes() == data


def test_wrong_hash_is_rejected_without_modifying_snapshot(tmp_path):
    path = tmp_path / "fixture.flp"
    data = snapshot_bytes()
    path.write_bytes(data)
    with pytest.raises(ValueError, match="SHA256"):
        parse_snapshot(path, "0" * 64)
    assert path.read_bytes() == data
