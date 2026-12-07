from fl_studio_mcp.utils.mixer_tracks import (
    _is_delete,
    confirms_single_track,
    predict_delete,
    selected_strip_x,
    title_matches,
    unused_reasons,
)


def _state():
    def insert(i, name):
        return {"index": i, "name": name, "color": 0, "slots": []}

    return {
        "channels": [{"index": 0, "target_mixer": 1}, {"index": 1, "target_mixer": 4}],
        "mixer": [
            {"index": 0, "name": "Master", "fixed": "master", "color": 0, "slots": []},
            insert(1, "Kick"), insert(2, "Unused"), insert(3, "Insert 3"), insert(4, "Bass"),
            {"index": 5, "name": "", "fixed": "utility", "color": 0, "slots": []},
        ],
        "routes": [
            {"source_track": 1, "destination_track": 0, "level": 0.8},
            {"source_track": 2, "destination_track": 0, "level": 0.8},
            {"source_track": 2, "destination_track": 4, "level": 0.0},
            {"source_track": 4, "destination_track": 0, "level": 0.8},
        ],
    }


def test_unused_reasons_report_channels_and_sends():
    state = _state()
    assert unused_reasons(state, 2) == []
    assert unused_reasons(state, 4) == ["channels [1] are routed to it", "inserts [2] send to it"]


def test_predict_delete_shifts_names_targets_and_routes():
    after = predict_delete(_state(), 2)
    assert [(r["index"], r["name"]) for r in after["mixer"]] == [
        (0, "Master"), (1, "Kick"), (2, "Insert 2"), (3, "Bass"), (4, ""),
    ]
    assert [r["target_mixer"] for r in after["channels"]] == [1, 3]
    routes = [(r["source_track"], r["destination_track"]) for r in after["routes"]]
    assert routes == [(1, 0), (3, 0)]


def test_delete_item_and_menu_title_matching():
    assert _is_delete("Delete Del") and _is_delete("Delete") and _is_delete("Def Delete")
    assert not _is_delete("Insert one")
    assert not _is_delete("Reset selected track(s) to default")
    assert title_matches("Mixer track (No Money Metal)", "No Money Metal")
    assert title_matches("Mixer track (KSHMR Tambourine 11 - Sh", "KSHMR Tambourine 11 - Short")
    assert not title_matches("Mixer track (Drop Kick 01)", "Drop Kick 02")
    assert not title_matches("Mixer track", "Drop Kick 02")
    assert title_matches("t.{ixer track (No Money Metal)", "No Money Metal")
    assert title_matches("track (VEDNI open Hat 070)", "VEDM Open Hat 070")


def test_selected_strip_x_finds_the_green_outline():
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (400, 800), (50, 58, 64))
    draw = ImageDraw.Draw(image)
    assert selected_strip_x(image) is None
    draw.rectangle((266, 70, 287, 600), outline=(168, 228, 74))
    assert selected_strip_x(image) == 276.5
    draw.line((100, 70, 100, 600), fill=(168, 228, 74))
    assert selected_strip_x(image) is None


def test_delete_prompt_must_name_a_single_track():
    assert confirms_single_track("This will delete 1 selected mixer track(s). Are you sure?")
    assert not confirms_single_track("This will delete 3 selected mixer track(s). Are you sure?")
