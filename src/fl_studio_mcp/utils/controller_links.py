"""Link a plugin parameter to an internal controller (e.g. an automation clip).

Structured part (controller script, mcp_links.py): locate the parameter in Browser >
Current project, open its item menu, move the menu highlight with ui.down(), and
verify the finished link in Current project > Remote control.

FL's API cannot activate a popup item or edit the Remote control settings dialog,
so those steps use background window messages (no pointer movement, no focus
change). Every highlighted menu row is read back with local Windows OCR before it
is activated, and the dialog is checked for the right parameter and controller
before Accept.
"""

from __future__ import annotations

import time

from fl_studio_mcp.utils.background_ui import VK_ESCAPE, VK_RETURN, BackgroundUI
from fl_studio_mcp.utils.windows_ui import FLWindows

_POPUP = "TQuickPopupMenuWindow"
_DIALOG = "TMIDIInputForm"
_DIALOG_TITLE = "Remote control settings"
_MAX_MENU_ITEMS = 400
_CONFUSABLE = str.maketrans({"|": "l", "!": "l", "i": "l", "1": "l", "ı": "l", "0": "o"})
_CHECK_GLYPHS = {"v", "✓", "√", "/", "y", "~", "✔"}


def normalize(text: str) -> str:
    """Compare OCR text loosely: case, punctuation and |/I/l/1 confusions ignored."""
    return "".join(ch for ch in text.casefold().translate(_CONFUSABLE) if ch.isalnum())


_PANEL_LABELS = (normalize("Internal controller"), normalize("Record automation"))


def menu_label(text: str) -> str:
    words = text.split()
    if len(words) > 1 and words[0].casefold() in _CHECK_GLYPHS:
        words = words[1:]
    return normalize(" ".join(words))


def truncated_match(observed: str, expected: str) -> bool:
    """Match a label FL may have shortened with an ellipsis that OCR then garbled."""
    seen, wanted = normalize(observed), normalize(expected)
    if seen == wanted:
        return True
    stem = seen[:-2]
    return len(stem) >= min(12, len(wanted) - 1) and wanted.startswith(stem)


def _command(connection, action, params=None, timeout=20.0):
    result = connection.send_command(action, params or {}, timeout=timeout)
    if not result.get("success") or result.get("error"):
        raise RuntimeError(result.get("error") or "FL Studio rejected " + action)
    return result


def _read_texts(image, box, scales=(2, 1, 3)):
    """OCR one row band at several scales; FL's bold and tiny glyphs vary by scale."""
    from PIL import ImageOps

    from fl_studio_mcp.utils.arrangement_windows import _picture_records

    left, top, right, bottom = box
    crop = image.crop(
        (max(0, left), max(0, top - 2), min(image.width, right), min(image.height, bottom + 2))
    )
    gray = ImageOps.autocontrast(ImageOps.grayscale(crop)).convert("RGB")
    for scale in scales:
        records = _picture_records(gray, (0, 0), pre_scale=scale)
        yield " ".join(record["text"] for record in records)


def _changed_rows(first, second):
    from PIL import ImageChops

    if first.size != second.size:
        raise RuntimeError("FL popup menu changed size while it was being read")
    difference = ImageChops.difference(first, second).convert("L")
    width, height = difference.size
    pixels = difference.load()
    return {y for y in range(height) if any(pixels[x, y] > 40 for x in range(width))}


class _Menu:
    """Read and drive one open FL popup menu."""

    def __init__(self, connection, ui: BackgroundUI, hwnd):
        self.connection, self.ui, self.hwnd = connection, ui, hwnd
        self.color = None

    def capture(self):
        """Return a settled frame: FL fades menus in and enables items lazily."""
        from PIL import ImageChops

        # Highlight fades can move by less than the noise threshold per frame, so
        # compare frames ~150 ms apart. A settled menu still shimmers by up to ~25
        # levels; fades change pixels by ~100.
        frames = [self.ui.capture(self.hwnd)]
        for _ in range(80):
            time.sleep(0.05)
            frames.append(self.ui.capture(self.hwnd))
            if len(frames) < 4:
                continue
            older, current = frames[-4], frames[-1]
            if current.size == older.size and not ImageChops.difference(
                current, older
            ).convert("L").point(lambda value: 255 if value > 30 else 0).getbbox():
                return current
        raise RuntimeError("FL popup menu kept changing while it was being read")

    def move(self, steps):
        state = _command(self.connection, "links.menuMove", {"steps": steps}, timeout=5.0)
        if not state.get("popup_open"):
            raise RuntimeError("FL popup menu closed unexpectedly")

    def learn_highlight(self):
        """Find the theme's highlight colour from the rows one ui.down() changes."""
        first = self.capture()
        self.move(1)
        second = self.capture()
        self.move(1)
        third = self.capture()
        rows = sorted(_changed_rows(first, second) & _changed_rows(second, third))
        if not 6 <= len(rows) <= 80:
            raise RuntimeError("Cannot identify the FL menu highlight")
        band = second.crop((0, rows[0], second.width, rows[-1] + 1))
        colors = band.getcolors(band.width * band.height)
        self.color = max(colors)[1]

    def highlight(self, image):
        from PIL import Image, ImageChops

        solid = Image.new("RGB", image.size, self.color)
        channels = ImageChops.difference(image, solid).split()
        distance = ImageChops.lighter(ImageChops.lighter(channels[0], channels[1]), channels[2])
        mask = distance.point(lambda value: 255 if value <= 8 else 0)
        width, height = mask.size
        pixels = mask.load()
        counts = [sum(1 for x in range(width) if pixels[x, y]) for y in range(height)]
        peak = max(counts)
        rows = [y for y, count in enumerate(counts) if peak and count >= peak * 0.4]
        if not rows or not 6 <= rows[-1] - rows[0] + 1 <= 80:
            raise RuntimeError("Cannot locate the highlighted FL menu row")
        box = mask.crop((0, rows[0], width, rows[-1] + 1)).getbbox()
        return box[0], rows[0], box[2], rows[-1] + 1

    def items(self):
        """Read every enabled item once, in menu order, without activating any."""
        self.learn_highlight()
        return self._scan(lambda text: False)[0]

    def _scan(self, matches):
        seen, found, start = [], [], None
        for step in range(_MAX_MENU_ITEMS + 1):
            image = self.capture()
            box = self.highlight(image)
            if start is None:
                start = box
            elif box == start:
                break
            texts = list(_read_texts(image, box))
            seen.append(texts[0])
            if any(matches(text) for text in texts):
                found.append((step, box))
            self.move(1)
        else:
            raise RuntimeError("FL menu is longer than the supported bound")
        return seen, found

    def select(self, matches, description):
        """Cycle once through every enabled item, then activate the single match."""
        self.learn_highlight()
        seen, found = self._scan(matches)
        if len(found) != 1:
            raise RuntimeError(
                "Expected exactly one menu item for %s, found %d; menu read as: %s"
                % (description, len(found), "; ".join(seen)[:1500])
            )
        step, box = found[0]
        if step:
            self.move(step)
        image = self.capture()
        if self.highlight(image) != box or not any(matches(t) for t in _read_texts(image, box)):
            raise RuntimeError("FL menu highlight moved away from " + description)
        self.ui.post_key(self.hwnd, VK_RETURN)
        self.ui.wait_closed(self.hwnd)


def _dialog_selector(window, ui, dialog, param_name):
    """Check the dialog belongs to the parameter; return the Internal controller panel."""
    from fl_studio_mcp.utils.arrangement_windows import _picture_records

    image = ui.capture(dialog)
    records = _picture_records(image, (0, 0))
    if not any(normalize(r["text"]) == normalize(param_name) for r in records[:4]):
        raise RuntimeError(
            "Remote control settings opened for a different parameter: "
            + " | ".join(r["text"] for r in records[:4])
        )
    panels = window.children(parent=dialog, class_name="TVectorPanel", title="Internal controller")
    if len(panels) != 1:
        raise RuntimeError("Cannot find the Internal controller panel")
    panel = panels[0]
    dl, dt, _, _ = window.rect(dialog)
    pl, pt, pr, pb = window.rect(panel)
    rows = [
        r
        for r in records
        if pt - dt + 14 <= (r["rect"][1] + r["rect"][3]) / 2 <= pb - dt
        and pl - dl <= r["rect"][0] < pr - dl
        and not normalize(r["text"]).startswith(_PANEL_LABELS)
    ]
    if len(rows) == 1:
        rect = rows[0]["rect"]
        box = (pl - dl + 4, round(rect[1]), pr - dl - 4, round(rect[3]))
    else:  # an empty selector shows no text; FL draws it under the panel title
        middle = round(pt - dt + (pb - pt) * 0.43)
        box = (pl - dl + 4, middle - 7, pr - dl - 4, middle + 7)
    return image, panel, box


_NONE = "(none)"


def link_parameter(connection, plugin_index, param_index, controller, slot_index=-1):
    """Link one plugin parameter to a named internal controller and verify it."""
    if not isinstance(controller, str) or normalize(controller) in ("", normalize(_NONE)):
        raise ValueError("controller must name an internal controller")
    return _set_controller(connection, plugin_index, param_index, controller, slot_index)


def unlink_parameter(connection, plugin_index, param_index, slot_index=-1):
    """Clear a parameter's internal-controller link (Internal controller = (none))."""
    return _set_controller(connection, plugin_index, param_index, _NONE, slot_index)


def _set_controller(connection, plugin_index, param_index, controller, slot_index):
    params = {"plugin_index": plugin_index, "param_index": param_index, "slot_index": slot_index}
    with connection.transaction(), FLWindows(activate=False) as window:
        ui = BackgroundUI(window)
        ui.require_restored()
        if window.windows(_POPUP) or window.windows(_DIALOG):
            raise RuntimeError("Close FL Studio's open menus and Remote control dialogs first")
        clips = _command(connection, "links.controllers")["automation_clips"]
        same = [clip for clip in clips if normalize(clip["name"]) == normalize(controller)]
        if len(same) > 1:
            raise RuntimeError(
                "Several automation clips share this name; rename them so it is unique: "
                + ", ".join(str(clip["channel"]) for clip in same)
            )
        target = _command(connection, "links.prepare", params)
        if controller == _NONE and not target["existing_links"]:
            _command(connection, "links.finish", params)
            return {
                "status": "not_linked",
                "link_name": target["link_name"],
                "parameter": target["param_name"],
                "verification": "Browser > Current project > Remote control readback",
            }
        dialog = None
        try:
            _command(connection, "links.openMenu")
            popup = ui.wait_windows(_POPUP)[0]
            _Menu(connection, ui, popup).select(
                lambda text: menu_label(text) == normalize("Link to controller"),
                "Link to controller",
            )
            dialog = ui.wait_windows(_DIALOG, title=_DIALOG_TITLE)[0]
            _, panel, box = _dialog_selector(window, ui, dialog, target["param_name"])
            pl, pt, _, _ = window.rect(panel)
            dl, dt, _, _ = window.rect(dialog)
            ui.post_click(panel, ((box[0] + box[2]) / 2 + dl - pl, (box[1] + box[3]) / 2 + dt - pt))
            chooser = ui.wait_windows(_POPUP)[0]
            _Menu(connection, ui, chooser).select(
                lambda text: normalize(text) == normalize(controller), repr(controller)
            )
            image = ui.capture(dialog)
            shown = list(_read_texts(image, box))
            if not any(truncated_match(text, controller) for text in shown):
                raise RuntimeError(
                    "Remote control settings did not show the chosen controller: " + shown[0]
                )
            ui.post_key(dialog, VK_RETURN)  # Accept is the dialog's default button
            ui.wait_closed(dialog)
            dialog = None
        except Exception as exc:
            # Close popups before cancelling the dialog: while FL's controller list
            # is open, Escape on the dialog is ignored, and the scripting API's
            # closeActivePopupMenu is refused while the modal dialog is up.
            problems = []
            for menu in window.windows(_POPUP):
                try:
                    ui.post_key(menu, VK_ESCAPE)
                    ui.wait_closed(menu)
                except RuntimeError as cleanup:
                    problems.append("a popup menu is still open: " + str(cleanup))
            if dialog is not None:
                try:
                    ui.post_key(dialog, VK_ESCAPE)
                    ui.wait_closed(dialog)
                except RuntimeError as cleanup:
                    problems.append("Remote control settings is still open: " + str(cleanup))
            try:
                _command(connection, "links.finish", params)
            except RuntimeError as cleanup:
                problems.append(str(cleanup))
            if problems:
                raise RuntimeError(str(exc) + "; cleanup: " + "; ".join(problems)) from exc
            raise
        done = _command(connection, "links.finish", params)
        result = {
            "link_name": target["link_name"],
            "parameter": target["param_name"],
            "controller": controller,
            "value_before": target["value"],
            "value_after": done.get("value"),
        }
        if controller == _NONE:
            if done.get("link_count", 0):
                # The Remote control entry also covers MIDI-controller links,
                # which the Internal controller selector does not remove.
                result["status"] = "internal_controller_cleared"
                result["remaining_links"] = done["link_count"]
            else:
                result["status"] = "unlinked"
            result["verification"] = "Browser > Current project > Remote control readback"
            return result
        if done.get("link_count", 0) < 1:
            raise RuntimeError(
                "FL closed the dialog but Remote control has no link for " + target["link_name"]
            )
        result["status"] = "relinked" if target["existing_links"] else "linked"
        result["verification"] = (
            "OCR-checked menu item and dialog controller; "
            "link present in Browser > Current project > Remote control"
        )
        return result


def list_links(connection):
    with connection.transaction():
        return _command(connection, "links.list")["remote_links"]
