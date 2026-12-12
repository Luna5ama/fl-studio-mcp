"""Offline FL Studio project construction. No test launches FL Studio."""

import hashlib
import json
import os
import struct
import wave
from pathlib import Path
from zipfile import ZipFile

import pytest
from pydantic import ValidationError

from fl_studio_mcp.tools.sampler_project import SamplerPlan, create_project


def wav(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as fp:
        fp.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
        fp.writeframes(b"\x40\x01\x20\x01" * 512)
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def plan(tmp_path):
    path = tmp_path / "Sounds" / "弦 01.wav"
    return {
        "title": "Sampler project",
        "bpm": 127.625,
        "sample_paths": "relative",
        "channels": [
            {
                "name": "String",
                "insert": 1,
                "root": 63,
                "release": 2000,
                "path": str(path),
                "sha256": wav(path),
            },
            {"name": "Double", "insert": 2, "path": str(path)},
        ],
        "tracks": [{"name": "Chords"}, {"name": "Sweep"}],
        "patterns": [
            {
                "name": "A",
                "notes": [
                    {"time": 0, "length": 768, "key": 58, "channel": 0, "velocity": 90, "pan": 20},
                    {
                        "time": 384,
                        "length": 96,
                        "key": 61,
                        "channel": 0,
                        "slide": True,
                        "fine": 108,
                    },
                    {"time": 0, "length": 256, "key": 65, "channel": 1},
                ],
            }
        ],
        "clips": [{"pattern": 1, "track": 1, "start": 0, "length": 768}],
        "mixer": [
            {"name": "Master", "effects": ["limiter"]},
            {"name": "Strings", "effects": ["lowpass"], "sends": [{"insert": 2, "level": 0.25}]},
            {"name": "Room", "effects": ["room"]},
        ],
        "automation": [
            {
                "name": "Cutoff",
                "track": 2,
                "indices": [1],
                "target": "filter_cutoff",
                "starts": [0, 384],
                "points": [{"time": 0, "value": 0.3}, {"time": 384, "value": 0.99}],
            }
        ],
        "markers": [{"time": 0, "name": "Verse"}],
    }


@pytest.mark.parametrize(
    "path,value",
    [
        (("tracks", 0, "group_with_above"), True),
        (("tracks", 1, "group_with_above"), 1),
        (("tracks", 1, "height"), float("nan")),
        (("tracks", 0, "height"), -0.1),
        (("tracks", 0, "height"), 8.01),
        (("channels", 1, "name"), "STRING"),
        (("channels", 1, "insert"), 3),
        (("channels", 0, "release"), True),
        (("channels", 0, "volume"), float("nan")),
        (("mixer", 1, "sends", 0, "insert"), 1),
        (("mixer", 1, "effects"), ["room"]),
        (("mixer", 2, "effects"), [{"kind": "stereo_enhancer", "separation": -129}]),
        (("mixer", 2, "effects"), [{"kind": "stereo_enhancer", "phase_offset": 257}]),
        (("mixer", 2, "effects"), [{"kind": "stereo_enhancer", "phase_offset": 1.75}]),
        (("mixer", 2, "effects"), [{"kind": "stereo_enhancer", "separation_first": "false"}]),
        (("mixer", 2, "effects"), [{"kind": "stereo_enhancer", "filename": "other.fst"}]),
        (("mixer", 2, "effects"), [{"phase_offset": 80}]),
        (("automation", 0, "indices"), [1, 1]),
        (("automation", 0, "points", 0, "time"), 1),
        (("automation", 0, "points", 1, "time"), 0),
        (("automation", 0, "starts"), [0, 383]),
        (("automation", 0, "track"), 3),
        (("pattern",), []),
        (("patterns", 0, "notes", 0, "channel"), 2),
        (("patterns", 0, "notes", 0, "time"), 0x3FFFFFF),
        (("patterns", 0, "notes", 0, "slide"), "false"),
        (("clips", 0, "pattern"), 0),
        (("clips", 0, "track"), 3),
        (("clips", 0, "start"), 0x3FFFFFF),
    ],
)
def test_strict_references_and_ranges(plan, path, value):
    SamplerPlan.model_validate(plan)
    cursor = plan
    for key in path[:-1]:
        cursor = cursor[key]
    cursor[path[-1]] = value
    with pytest.raises(ValidationError):
        SamplerPlan.model_validate(plan)


def test_relative_and_bundled_sources(plan, tmp_path):
    pytest.importorskip("flpkit")
    from fl_studio_mcp.utils.sampler_flp import _sources

    obj = SamplerPlan.model_validate(plan)
    names, refs = _sources(obj, tmp_path / "example.flp")
    assert names == [r"Sounds\弦 01.wav"] * 2
    assert len(refs) == 1
    names, refs = _sources(obj, tmp_path / "example.zip")
    assert names == ["弦 01.wav"] * 2
    assert len(refs) == 1
    with pytest.raises(ValueError, match="outside"):
        _sources(obj, tmp_path / "elsewhere" / "another.flp")
    extra = tmp_path / "Other" / "弦 01.WAV"
    wav(extra)
    obj.channels[1].path = str(extra)
    with pytest.raises(ValueError, match="Duplicate"):
        _sources(obj, tmp_path / "dup.zip")
    obj.channels[0].sha256 = "0" * 64
    with pytest.raises(ValueError, match="SHA256"):
        _sources(obj, tmp_path / "stale.flp")
    obj.channels[0].path = "relative.wav"
    with pytest.raises(ValueError, match="absolute"):
        _sources(obj, tmp_path / "path.flp")


def test_project_preflight(tmp_path, plan):
    pytest.importorskip("flpkit")
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps(plan))
    dest = tmp_path / "output.flp"
    with pytest.raises(ValueError, match="Plan SHA256"):
        create_project(spec, "0" * 64, dest, tmp_path)
    assert not dest.exists()
    dest.write_bytes(b"original")
    with pytest.raises(FileExistsError):
        create_project(spec, "0" * 64, dest, tmp_path)
    assert dest.read_bytes() == b"original"


def test_bundle_catches_a_sample_changed_between_reads(tmp_path):
    pytest.importorskip("flpkit")
    from fl_studio_mcp.utils.sampler_flp import _bundle

    flp = tmp_path / "staged.flp"
    flp.write_bytes(b"example")
    path = tmp_path / "x.wav"
    digest = wav(path)
    path.write_bytes(path.read_bytes() + b"changed")
    with pytest.raises(RuntimeError, match="changed"):
        _bundle(tmp_path / "stage.zip", flp, [("x.wav", path, digest)])


@pytest.mark.skipif(not os.environ.get("FL_STUDIO_INSTALL_DIR"), reason="needs factory templates")
def test_real_factory_round_trip(tmp_path, plan):
    plan["tracks"][0].update(name="和弦", height=1.25, color="60aac6")
    plan["tracks"][1].update(group_with_above=True, height=0.625)
    pytest.importorskip("flpkit")
    from fl_studio_mcp.utils.sampler_flp import _read

    spec = tmp_path / "plan.json"
    spec.write_text(json.dumps(plan), encoding="utf-8-sig")
    digest = hashlib.sha256(spec.read_bytes()).hexdigest()
    for ext in (".flp", ".zip"):
        dest = tmp_path / ("arrangement" + ext)
        info = create_project(spec, digest, dest, os.environ["FL_STUDIO_INSTALL_DIR"])
        assert info["success"] and info["wav_files"] == 1
        assert info["sha256"] == hashlib.sha256(dest.read_bytes()).hexdigest()
        assert (info["notes"], info["playlist_clips"], info["end_ticks"]) == (3, 3, 768)
        if ext == ".zip":
            with ZipFile(dest) as package:
                assert package.namelist() == ["arrangement.flp", "弦 01.wav"]
                assert package.read("弦 01.wav") == Path(plan["channels"][0]["path"]).read_bytes()
                payload = package.read("arrangement.flp")
            name = "弦 01.wav"
        else:
            payload = dest.read_bytes()
            name = r"Sounds\弦 01.wav"
        assert hashlib.sha256(payload).hexdigest() == info["flp_sha256"]
        paths = [v.decode("utf-16-le").rstrip("\0") for n, v in _read(payload) if n == 196]
        assert paths == [name, name]
    assert not list(tmp_path.glob(".flp-check-*"))


def test_stereo_slot_readback(plan):
    pytest.importorskip("flpkit")
    from types import SimpleNamespace

    from fl_studio_mcp.utils.sampler_flp import _verify_effects

    plan["automation"] = []
    plan["mixer"][1]["effects"] = [{"kind": "stereo_enhancer"}]
    plan["mixer"][0]["effects"] = plan["mixer"][2]["effects"] = []
    model = SamplerPlan.model_validate(plan)
    fx = model.mixer[1].effects[0]
    assert fx.separation == fx.phase_offset == 0 and fx.separation_first is True
    name = "Fruity Stereo Enhancer"
    state = struct.pack("<6i", 0, 256, 0, 0, 1, 0)
    factory = SimpleNamespace(fx={fx: (name, state)})
    block = [
        (103, b""),
        (201, name.encode("utf-16-le")),
        (212, struct.pack("<II", 1, 0)),
        (155, b""),
        (128, b""),
        (41, b""),
        (213, state),
        (98, b"\0\0"),
    ]
    _verify_effects(model, block, factory)
    for pos, value in [
        (6, (213, state[:-4])),
        (7, (98, b"\1\0")),
        (2, (212, b"short")),
        (2, (212, struct.pack("<II", 2, 0))),
        (3, (99, b"")),
    ]:
        altered = block.copy()
        altered[pos] = value
        with pytest.raises(RuntimeError, match="readback"):
            _verify_effects(model, altered, factory)


@pytest.mark.skipif(not os.environ.get("FL_STUDIO_INSTALL_DIR"), reason="needs factory templates")
def test_two_stereo_enhancers_keep_order_and_settings(tmp_path, plan):
    pytest.importorskip("flpkit")
    from fl_studio_mcp.utils.sampler_flp import _read

    plan["mixer"][1]["effects"] = [
        {
            "kind": "stereo_enhancer",
            "separation": -18,
            "phase_offset": 80,
            "separation_first": False,
        },
        "lowpass",
        {"kind": "stereo_enhancer", "separation": 24, "phase_offset": -80},
    ]
    spec = tmp_path / "stereo.json"
    spec.write_text(json.dumps(plan), encoding="utf-8")
    dest = tmp_path / "stereo.flp"
    digest = hashlib.sha256(spec.read_bytes()).hexdigest()
    create_project(spec, digest, dest, os.environ["FL_STUDIO_INSTALL_DIR"])
    events = _read(dest.read_bytes())
    slots = [
        (struct.unpack_from("<II", events[i + 1][1]), struct.unpack("<6i", events[i + 5][1]))
        for i, (n, d) in enumerate(events)
        if n == 201 and d.decode("utf-16-le").strip("\0") == "Fruity Stereo Enhancer"
    ]
    assert slots == [
        ((1, 0), (0, 256, -18, 80, 0, 0)),
        ((1, 2), (0, 256, 24, -80, 1, 0)),
    ]


@pytest.mark.parametrize(
    "region",
    [
        {"low": -1, "high": 60},
        {"low": 0, "high": 128},
        {"low": 60, "high": 59},
        {"low": 3.5, "high": 4},
        {"low": 1},
        {"low": False, "high": 7},
    ],
)
def test_invalid_keyboard_range(plan, region):
    plan["channels"][0]["key_region"] = region
    with pytest.raises(ValidationError):
        SamplerPlan.model_validate(plan)


@pytest.mark.parametrize("children", [[], [-1], [3], [2], [1, 0, 1], ["1"], [True]])
def test_layer_requires_valid_distinct_samplers(plan, children):
    plan["channels"].append({"kind": "layer", "name": "Split", "children": children})
    with pytest.raises(ValidationError):
        SamplerPlan.model_validate(plan)


def test_no_nested_layers_or_sampler_fields_on_layer(plan):
    plan["channels"].extend(
        [
            {"kind": "layer", "name": "Split", "children": [0, 1]},
            {"kind": "layer", "name": "Invalid", "children": [2]},
        ]
    )
    with pytest.raises(ValidationError, match="distinct Sampler"):
        SamplerPlan.model_validate(plan)
    plan["channels"].pop()
    plan["channels"][-1]["path"] = plan["channels"][0]["path"]
    with pytest.raises(ValidationError):
        SamplerPlan.model_validate(plan)


def test_layer_readback_verifies_child_owner_and_region(plan):
    pytest.importorskip("flpkit")
    from fl_studio_mcp.utils.sampler_flp import _frame, _verify_channels

    plan["channels"][1]["key_region"] = {"low": 65, "high": 65}
    plan["channels"].append({"kind": "layer", "name": "Split", "children": [1, 0]})
    plan["automation"] = []
    score = SamplerPlan.model_validate(plan)

    def event(n, value):
        return n, _frame(n, value)[1:]

    def params(low, high):
        return 215, bytes(68) + struct.pack("<II", low, high)

    events = [
        event(64, 0),
        event(21, 0),
        event(104, 1),
        params(0, 256),
        (196, b"x\x00"),
        event(135, 63),
        event(64, 1),
        event(21, 0),
        event(104, 2),
        params(65, 65),
        (196, b"y\x00"),
        event(135, 60),
        event(64, 2),
        event(21, 3),
        event(104, 0),
        event(94, 1),
        event(94, 0),
        params(0, 256),
    ]
    _verify_channels(score, events, ["x", "y"])
    for index, bad in (
        (9, params(65, 66)),
        (9, (215, bytes(75))),
        (13, event(21, 0)),
        (15, event(94, 0)),
        (16, event(94, 1)),
        (16, event(104, 0)),
    ):
        with pytest.raises(RuntimeError, match="readback"):
            _verify_channels(score, [*events[:index], bad, *events[index + 1 :]], ["x", "y"])


@pytest.mark.skipif(not os.environ.get("FL_STUDIO_INSTALL_DIR"), reason="needs factory templates")
def test_layer_before_and_after_sampler_roundtrip(tmp_path, plan):
    pytest.importorskip("flpkit")
    from fl_studio_mcp.utils.sampler_flp import _read, _uint

    plan["channels"][0]["key_region"] = {"low": 0, "high": 64}
    plan["channels"][1]["key_region"] = {"low": 65, "high": 127}
    plan["channels"].insert(0, {"kind": "layer", "name": "Piano", "children": [2, 1]})
    plan["channels"].append({"kind": "layer", "name": "Other", "children": [1]})
    plan["patterns"][0]["notes"][-1]["channel"] = 0
    plan["patterns"][0]["notes"].append({"channel": 3, "time": 512, "length": 64, "key": 50})
    spec = tmp_path / "layers.json"
    spec.write_text(json.dumps(plan), encoding="utf-8")
    digest = hashlib.sha256(spec.read_bytes()).hexdigest()
    dest = tmp_path / "split.zip"
    info = create_project(spec, digest, dest, os.environ["FL_STUDIO_INSTALL_DIR"])
    assert info["success"]
    assert (info["layers"], info["wav_files"], info["notes"]) == (2, 1, 4)
    with ZipFile(dest) as package:
        assert package.namelist() == ["split.flp", "弦 01.wav"]
        events = _read(package.read("split.flp"))
    assert [_uint(raw) for tag, raw in events if tag == 21][:4] == [3, 0, 0, 3]
    assert [_uint(raw) for tag, raw in events if tag == 94] == [2, 1, 1]
    assert [struct.unpack_from("<II", v, 68) for n, v in events if n == 215][:4] == [
        (0, 256),
        (0, 64),
        (65, 127),
        (0, 256),
    ]


def test_playlist_row_layout_and_readback(plan):
    pytest.importorskip("flpkit")
    from fl_studio_mcp.utils.sampler_flp import _playlist_row, _verify_playlist_rows

    plan["tracks"][1].update(group_with_above=True, height=0.75, color="A8773E")
    plan["tracks"].append({"name": "New section", "height": 0.0})
    score = SamplerPlan.model_validate(plan)
    events = []
    for i, row in enumerate(score.tracks, 1):
        base = struct.pack("<I", i) + bytes(range(4, 70))
        raw = _playlist_row(base, row)
        assert raw[8:13] == base[8:13]
        assert raw[17:46] == base[17:46]
        assert raw[47:] == base[47:]
        events.extend([(238, raw), (43, b"\1"), (239, (row.name + "\0").encode("utf-16le"))])
    assert events[0][1][46] == events[6][1][46] == 0
    assert events[3][1][46] == 1
    assert events[3][1][4:8] == bytes.fromhex("a8773e00")
    assert struct.unpack_from("<f", events[3][1], 13)[0] == 0.75
    _verify_playlist_rows(score, events)
    for i in (0, 4, 13, 46):
        changed = bytearray(events[3][1])
        changed[i] ^= 1
        with pytest.raises(RuntimeError, match="Playlist"):
            _verify_playlist_rows(score, [*events[:3], (238, bytes(changed)), *events[4:]])
    for bad in (events[:-1], events[:-3], events + events[:3], events + events[-1:]):
        with pytest.raises(RuntimeError, match="Playlist"):
            _verify_playlist_rows(score, bad)
    with pytest.raises(ValueError, match="Playlist"):
        _playlist_row(bytes(69), score.tracks[0])


def large_plan(plan, count):
    # Two sampler voices at opposite ends of the rack, plus a late Layer
    # and an automation channel. Many voices can share a source WAV.
    base = plan["channels"][0]
    plan["channels"] = [dict(base, name=f"Voice {i}") for i in range(count - 2)]
    plan["channels"].append({"kind": "layer", "name": "Relay", "children": [count - 3]})
    plan["patterns"][0]["notes"][0]["channel"] = count - 3
    plan["patterns"][0]["notes"][1]["channel"] = count - 3
    plan["patterns"][0]["notes"][-1]["channel"] = count - 2
    plan["automation"][0].update(target="channel_volume", indices=[count - 3])
    return plan


def test_large_rack_and_pattern_limits_are_independent(plan):
    doc = large_plan(plan, 4096)
    spec = SamplerPlan.model_validate(doc)
    assert spec.channels[-1].children == [4093]
    assert spec.channels[0].kind == "sampler"
    assert SamplerPlan.model_validate_json(spec.model_dump_json()) == spec
    schema = SamplerPlan.model_json_schema()["properties"]
    assert schema["channels"]["maxItems"] == 4096
    assert schema["patterns"]["maxItems"] == 999
    doc["channels"].append(dict(doc["channels"][0], name="Overflow"))
    with pytest.raises(ValidationError, match="4096 combined"):
        SamplerPlan.model_validate(doc)


def test_sampler_errors_identify_fields_without_per_channel_noise(tmp_path, plan):
    doc = large_plan(plan, 1030)
    for c in doc["channels"][:-1]:
        del c["insert"]
    del doc["mixer"]
    spec = tmp_path / "broken.json"
    spec.write_text(json.dumps(doc), encoding="utf-8")
    digest = hashlib.sha256(spec.read_bytes()).hexdigest()
    dest = tmp_path / "project.flp"
    with pytest.raises(ValueError, match="Invalid sampler plan") as caught:
        create_project(spec, digest, dest, tmp_path)
    msg = str(caught.value)
    assert "channels[0].insert" in msg and "1028 occurrences" in msg and "mixer" in msg
    assert "children" not in msg and len(msg) < 400
    assert not dest.exists()


@pytest.mark.skipif(not os.environ.get("FL_STUDIO_INSTALL_DIR"), reason="needs factory templates")
def test_high_channel_indices_roundtrip(tmp_path, plan):
    pytest.importorskip("flpkit")
    large_plan(plan, 1028)
    spec = tmp_path / "large.json"
    spec.write_text(json.dumps(plan), encoding="utf-8")
    digest = hashlib.sha256(spec.read_bytes()).hexdigest()
    dest = tmp_path / "large.flp"
    info = create_project(spec, digest, dest, os.environ["FL_STUDIO_INSTALL_DIR"])
    assert (info["channels"], info["layers"], info["automation_lanes"]) == (1028, 1, 1)
    assert info["notes"] == 3 and info["wav_files"] == 1
