"""Native format labels and actual sample containers must agree before publication."""

import struct
from types import SimpleNamespace

import pytest

from fl_studio_mcp.utils import project_files_windows as native


@pytest.mark.parametrize("invalid", [24, 32, True, "pcm32", "24bit", [], ""])
def test_unsupported_format_is_rejected_before_any_native_operation(invalid):
    with pytest.raises(ValueError, match="wav_format"):
        native.validate_wav_format(invalid)


def wav_data(bits, tag, valid=None):
    raw = struct.pack("<HHIIHH", tag, 2, 44100, 44100 * bits // 4, bits // 4, bits)
    if valid is not None:
        raw += struct.pack("<HHI", 22, valid, 3)
        raw += struct.pack("<I", 1) + bytes.fromhex("00001000800000aa00389b71")
    chunks = b"fmt " + struct.pack("<I", len(raw)) + raw
    chunks += b"data" + struct.pack("<I", bits // 4 * 8) + bytes(bits // 4 * 8)
    return b"RIFF" + struct.pack("<I", 4 + len(chunks)) + b"WAVE" + chunks


@pytest.mark.parametrize("requested,bits,tag", [
    ("pcm16", 16, 1), ("pcm24", 24, 1), ("float32", 32, 3),
])
def test_actual_riff_header_format_tags_are_verified(tmp_path, requested, bits, tag):
    p = tmp_path / "test.wav"
    p.write_bytes(wav_data(bits, tag))
    result = native.inspect_wav(p)
    assert result["format_tag"] == result["sample_format_tag"] == tag
    native.verify_wav_format(result, requested)
    with pytest.raises(RuntimeError, match="header"):
        native.verify_wav_format(result, "pcm24" if requested != "pcm24" else "float32")


def test_extensible_valid_bits_and_guid_are_not_assumed(tmp_path):
    p = tmp_path / "test.wav"
    p.write_bytes(wav_data(32, 0xFFFE, 24))
    result = native.inspect_wav(p)
    assert result["format_tag"] == 65534 and result["sample_format_tag"] == 1
    assert result["valid_bits_per_sample"] == 24 and result["bits_per_sample"] == 32
    with pytest.raises(RuntimeError, match="header"):
        native.verify_wav_format(result, "pcm24")
    data = bytearray(p.read_bytes())
    data[48] ^= 1  # corrupt extensible GUID, not the integer format code
    p.write_bytes(data)
    with pytest.raises(ValueError, match="GUID"):
        native.inspect_wav(p)


def test_native_readback_mismatch_stops_after_one_selection(monkeypatch):
    reads = iter([("pcm16", (20, 30)), ("pcm16", (20, 30))])
    actions = []
    monkeypatch.setattr(native, "_stable_wav_format", lambda *args: next(reads))
    window = SimpleNamespace(_check_point=lambda *args: None,
                             click=lambda point: actions.append(point),
                             choose_menu=lambda label: actions.append(label))
    with pytest.raises(RuntimeError, match="did not confirm"):
        native._set_wav_format(window, 1, "pcm24")
    assert actions == [(20, 30), "24Bit int"]


def test_omitted_format_keeps_existing_header_semantics():
    native.validate_wav_format(None)
    native.verify_wav_format({}, None)  # No implicit 16bit coercion or format read/set.


def test_wav_caption_never_reads_flac_depth_or_channel_mode(monkeypatch):
    from fl_studio_mcp.utils import arrangement_windows

    records = [
        {"text": "WAV bit depth", "rect": (0, 0, 80, 10), "words": []},
        {"text": "FLAC bit depth", "rect": (0, 70, 80, 80), "words": []},
        {"text": "243it int", "words": [
            {"text": "243it", "rect": (90, 0, 115, 10)},
            {"text": "int", "rect": (120, 0, 135, 10)},
            {"text": "Stereo", "rect": (180, 0, 220, 10)},
            {"text": "16Bit", "rect": (90, 70, 115, 80)},
            {"text": "int", "rect": (120, 70, 135, 80)},
        ]},
    ]
    window = SimpleNamespace(children=lambda *args, **kwargs: [4])
    monkeypatch.setattr(arrangement_windows, "_scan", lambda *args: records)
    assert native._wav_format_once(window, 1)[0] == "pcm24"


@pytest.mark.parametrize("requested,actual_bits", [("pcm24", 24), ("pcm24", 16), ("pcm16", 16)])
def test_auto_closed_render_restores_before_publication_and_rejects_wrong_header(
    monkeypatch, tmp_path, requested, actual_bits
):
    from contextlib import contextmanager

    events = []
    active_context = []
    window = SimpleNamespace(root=1, process_id=77, windows=lambda: [1],
                             text=lambda _: "test.flp - FL Studio",
                             press=lambda key: events.append(key))
    @contextmanager
    def native_scope():
        active_context.append(True)
        try:
            yield window
        finally:
            active_context.pop()

    monkeypatch.setattr(native, "FLWindows", native_scope)
    monkeypatch.setattr(native, "_file_dialog", lambda *args: 2)
    monkeypatch.setattr(native, "_render_window", lambda *args: 3)
    monkeypatch.setattr(native, "_submit_filename", lambda w, d, p, b: p.write_bytes(
        wav_data(actual_bits, 1)
    ))
    monkeypatch.setattr(native, "_set_render_scope", lambda *args: "Full song")
    monkeypatch.setattr(native, "_set_render_tail", lambda *args: "Leave remainder")
    monkeypatch.setattr(native, "_stable_wav_format", lambda *args: ("pcm16", (20, 30)))
    monkeypatch.setattr(native, "_set_wav_format", lambda *args: events.append("format"))
    monkeypatch.setattr(native, "_click_label", lambda *args: events.append("Start"))
    monkeypatch.setattr(native, "_stable_file", lambda p, inspect, *a, **k: inspect(p))

    def restore(conn, state, parent):
        assert not active_context, "Do not nest the old render and new idle dialog controllers"
        events.append("restore")
        state["wav_format_restoration"] = {"success": True, "actual": "pcm16"}

    monkeypatch.setattr(native, "restore_closed_render_format", restore)
    output = tmp_path / "result.wav"
    if requested == "pcm16":
        result = native.render_wav_file(None, output, False, 10, "full_song", requested)
        assert result["wav_format_restoration"] == {
            "attempted": False, "success": True, "actual": "pcm16",
            "strategy": "already_requested_format",
        }
        assert output.is_file()
        assert events == ["ctrl+r", "Start"]
    elif actual_bits == 24:
        result = native.render_wav_file(None, output, False, 10, "full_song", requested)
        assert result["wav_format_restoration"]["success"] and output.is_file()
        assert events[-1] == "restore"
    else:
        with pytest.raises(native.RenderOperationError, match="header"):
            native.render_wav_file(None, output, False, 10, "full_song", requested)
        assert not output.exists()
    assert events.count("Start") == 1
