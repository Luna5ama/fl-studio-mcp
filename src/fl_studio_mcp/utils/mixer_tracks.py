"""Delete unused Mixer inserts through FL's own track menu, without desktop input."""
import time
from copy import deepcopy

from fl_studio_mcp.utils.background_ui import VK_ESCAPE, BackgroundUI
from fl_studio_mcp.utils.controller_links import _POPUP, _command, _Menu, normalize
from fl_studio_mcp.utils.windows_ui import FLWindows

_DELETE = normalize("Delete")
# The row is "Delete" with a "Del" shortcut hint, which OCR may read as "Def"
# and may place before the label.
_DELETE_WORDS = {_DELETE, normalize("Del"), normalize("Def")}
_MIXER_FORM = "TFXForm"
_CONFIRM_FORM, _CONFIRM_TITLE = "TMsgForm", "Delete tracks"
_VK_Y, _VK_N = 0x59, 0x4E  # the dialog's Yes/No accelerators; Enter is ignored in background
_HEADER_BAND = (22, 50)  # track-number row below the Mixer caption, in form pixels


def _is_delete(text):
    words = [word for word in map(normalize, text.split()) if word]
    return _DELETE in words and set(words) <= _DELETE_WORDS


def unused_reasons(state, track):
    """Explain why an insert is still in use; an empty list means it is unused."""
    reasons = []
    feeders = [row["index"] for row in state["channels"] if row["target_mixer"] == track]
    if feeders:
        reasons.append(f"channels {feeders} are routed to it")
    senders = sorted({
        route["source_track"] for route in state["routes"]
        if route["destination_track"] == track
    })
    if senders:
        reasons.append(f"inserts {senders} send to it")
    return reasons


def predict_delete(state, track):
    """Inventory FL should show after deleting an unused insert."""
    state = deepcopy(state)

    def shift(index):
        return index - 1 if index > track else index

    rows = []
    for row in state["mixer"]:
        if row["index"] == track:
            continue
        index = shift(row["index"])
        if row["name"] == f"Insert {row['index']}":
            row["name"] = f"Insert {index}"
        row["index"] = index
        rows.append(row)
    state["mixer"] = rows
    for row in state["channels"]:
        row["target_mixer"] = shift(row["target_mixer"])
    state["routes"] = sorted(
        (
            {**route, "source_track": shift(route["source_track"]),
             "destination_track": shift(route["destination_track"])}
            for route in state["routes"] if route["source_track"] != track
        ),
        key=lambda route: (route["source_track"], route["destination_track"]),
    )
    return state


def _comparable(state):
    return {
        "mixer": [{k: v for k, v in row.items() if k != "id"} for row in state["mixer"]],
        "targets": [row["target_mixer"] for row in state["channels"]],
        "routes": state["routes"],
    }


def _mixer_form(window):
    forms = [
        h for h in window.windows(_MIXER_FORM) + window.children(class_name=_MIXER_FORM)
        if window.text(h).startswith("Mixer") and window.user.IsWindowVisible(h)
    ]
    if len(forms) != 1:
        raise RuntimeError("Show the Mixer window (it may stay behind other windows)")
    return forms[0]


def _ocr(image, box):
    from fl_studio_mcp.utils.arrangement_windows import _picture_records

    return _picture_records(image.crop(box), box[:2], pre_scale=2)


def _is_outline(pixel):
    red, green, blue = pixel
    return green > 170 and green - red > 40 and green - blue > 80


def selected_strip_x(image):
    """Centre x of the selected strip, from the bright green outline FL draws around it.

    Returns None unless exactly one pair of tall vertical outline edges is found.
    """
    pixels = image.load()
    width, height = image.size
    rows = range(60, max(61, int(height * 0.75)), 2)
    edges = [
        x for x in range(width)
        if sum(_is_outline(pixels[x, y]) for y in rows) >= len(rows) * 0.3
    ]
    groups = []
    for x in edges:
        if groups and x - groups[-1][-1] <= 2:
            groups[-1].append(x)
        else:
            groups.append([x])
    if len(groups) != 2 or not 12 <= groups[1][0] - groups[0][-1] <= 80:
        return None
    return (groups[0][0] + groups[1][-1]) / 2


def _strip_point(ui, form):
    """Return a point on the selected strip's header (form pixels)."""
    image = ui.capture(form)
    x = selected_strip_x(image)
    if x is None:
        raise RuntimeError("Cannot find the selected strip in the visible Mixer")
    return x, sum(_HEADER_BAND) / 2  # capture and click share the form origin


def title_matches(title, name):
    """Compare the menu title with the insert name.

    The title reads "Mixer track (<name>)". OCR can garble the first word and
    long names are cut at the menu edge, so match from "track" onwards. Letter
    pairs OCR reads for "m" are folded on both sides.
    """
    def fold(text):
        return normalize(text).replace("rn", "m").replace("nl", "m")  # normalize maps i to l

    observed, expected = fold(title), fold(f"track ({name})")
    start = observed.find("track")
    if start < 0:
        return False
    observed = observed[start:]
    return observed == expected or (
        len(observed) >= len("track") + 6 and expected.startswith(observed)
    )


def _open_menu(connection, ui, window, params, timeout=5.0):
    """Right-click the selected strip and check the menu title names the insert."""
    _command(connection, "organize.selectMixer", params)
    deadline = time.monotonic() + timeout
    summary = "system.getProjectSummary"
    while _command(connection, summary)["selected_mixer_track"] != params["track"]:
        if time.monotonic() >= deadline:
            raise RuntimeError("The Mixer did not select the insert")
        time.sleep(0.05)
    time.sleep(0.3)  # let the Mixer scroll the selected strip into view
    form = _mixer_form(window)
    ui.post_click(form, _strip_point(ui, form), button="right")
    popup = ui.wait_windows(_POPUP)[0]
    image = _Menu(connection, ui, popup).capture()  # wait for the fade-in to settle
    title = " ".join(record["text"] for record in _ocr(image, (0, 0, image.width, 22)))
    if not title_matches(title, params["name"]):
        ui.post_key(popup, VK_ESCAPE)
        ui.wait_closed(popup)
        raise RuntimeError(f"The opened menu belongs to another track: {title!r}")
    return popup


def confirms_single_track(text):
    """FL deletes every selected insert; only accept a prompt for exactly one."""
    return normalize("delete 1 selected mixer track") in normalize(text)


def _confirm_delete(ui, window, timeout=2.0):
    """Answer FL's "Delete tracks" prompt; it is skipped if "Remember my choice" was set."""
    try:
        dialog = ui.wait_windows(_CONFIRM_FORM, title=_CONFIRM_TITLE, timeout=timeout)[0]
    except RuntimeError:
        return
    image = ui.capture(dialog)
    text = " ".join(record["text"] for record in _ocr(image, (0, 0, image.width, image.height)))
    single = confirms_single_track(text)
    ui.post_key(dialog, _VK_Y if single else _VK_N)
    ui.wait_closed(dialog)
    if not single:
        raise RuntimeError(f"FL asked to delete more than the target insert: {text!r}")


def delete_mixer_track(connection, track, expected_name, confirm=False):
    with connection.transaction(), FLWindows(activate=False) as window:
        ui = BackgroundUI(window)
        ui.require_restored()
        if window.windows(_POPUP):
            raise RuntimeError("Close FL Studio's open menus first")
        state = _command(connection, "organize.inventory")["state"]
        rows = [row for row in state["mixer"] if row["index"] == track]
        if not rows or rows[0].get("fixed"):
            raise ValueError("Expected a real Mixer insert (not Master or the utility track)")
        row = rows[0]
        if row["name"] != expected_name:
            raise RuntimeError(f"Mixer insert {track} is named {row['name']!r}")
        reasons = unused_reasons(state, track)
        if reasons:
            raise RuntimeError(f"Mixer insert {track} is in use: " + "; ".join(reasons))
        params = {
            "track": track, "name": expected_name,
            "session": state["session"], "project": state["project"],
        }
        popup = _open_menu(connection, ui, window, params)
        try:
            menu = _Menu(connection, ui, popup)
            if not confirm:
                items = menu.items()
                return {
                    "status": "preview", "track": track, "name": expected_name,
                    "plugins": [slot.get("name") for slot in row["slots"]],
                    "menu_items": items,
                    "delete_item_found": any(_is_delete(text) for text in items),
                }
            menu.select(_is_delete, "Delete")
        finally:
            for open_menu in window.windows(_POPUP):
                ui.post_key(open_menu, VK_ESCAPE)
                ui.wait_closed(open_menu)
        _confirm_delete(ui, window)
        expected = _comparable(predict_delete(state, track))
        deadline = time.monotonic() + 5.0
        while True:
            after = _command(connection, "organize.inventory")["state"]
            if _comparable(after) == expected:
                break
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    f"Mixer readback after Delete does not match the prediction "
                    f"({len(state['mixer'])} -> {len(after['mixer'])} rows); "
                    "check FL and undo if needed"
                )
            time.sleep(0.1)
        return {
            "status": "deleted", "track": track, "name": expected_name,
            "mixer_rows": len(after["mixer"]), "routes": len(after["routes"]),
            "verification": "menu title OCR; full Mixer, channel target and route readback",
        }
