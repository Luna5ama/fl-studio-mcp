"""Controller-link tests: production code against fake FL Browser and popup menus."""

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from fl_studio_mcp.utils import controller_links as links

ROOT = Path(__file__).resolve().parents[1]
UP, DOWN, ITEM_MENU = 1001, 1002, 1003


class Node:
    def __init__(self, caption, file_type, children=(), expanded=False):
        self.caption, self.file_type = caption, file_type
        self.children, self.expanded = list(children), expanded


class Browser:
    """A visible-row tree model of FL's Browser with keyboard-style navigation."""

    def __init__(self, roots, focus):
        self.roots, self.focus, self.menu_requests = roots, focus, 0

    def rows(self):
        out = []

        def walk(nodes):
            for node in nodes:
                out.append(node)
                if node.expanded:
                    walk(node.children)

        walk(self.roots)
        return out

    def navigate(self, direction):
        rows = self.rows()
        index = rows.index(self.focus)
        index = max(0, index - 1) if direction == UP else min(len(rows) - 1, index + 1)
        self.focus = rows[index]

    def toggle(self, state):
        if self.focus.file_type <= -100:
            self.focus.expanded = bool(state)


def params(names):
    return [Node(name, -4) for name in names if name.strip()]


@pytest.fixture
def fl(monkeypatch):
    channel_names = ["Kick", "Synth", "Synth", "Clip"]
    channel_params = {1: ["Cutoff", "", "Reso"], 2: ["Cutoff", "Reso"], 3: []}
    slots = {(0, 1): ("EQ", ["Gain", "Freq"]), (2, 0): ("EQ", ["Gain", "Freq"])}
    track_names = ["Master", "Bus", "Bus"]
    generators = [
        Node(name + " (Master)", -106, params(channel_params.get(i, [])))
        for i, name in enumerate(channel_names)
    ]
    effects = [
        Node(slots[key][0] + " (" + track_names[key[0]] + ")", -106, params(slots[key][1]))
        for key in sorted(slots)
    ]
    effects[0].expanded = True  # stale expansion left by the user
    remote = [Node("Synth - Cutoff", -3), Node("Clip target", -3)]
    project = Node(
        "Current project",
        -101,
        [
            Node("History", -108),
            Node("Effects", -105, effects, expanded=True),
            Node("Generators", -104, generators),
            Node("Remote control", -103, remote),
        ],
        expanded=True,
    )
    browser = Browser([project, Node("Plugin database", -100)], effects[0].children[1])
    valid_slots = set(slots)
    ui = SimpleNamespace(
        getFocusedNodeCaption=lambda: browser.focus.caption + "",
        getFocusedNodeFileType=lambda: browser.focus.file_type,
        navigateBrowser=lambda direction, unused: browser.navigate(direction),
        toggleBrowserNode=browser.toggle,
        isBrowserAutoHide=lambda: 1,
        setBrowserAutoHide=lambda value: setattr(browser, "autohide", value),
        showWindow=lambda window: None,
        setFocused=lambda window: None,
        getFocused=lambda window: True,
        isInPopupMenu=lambda: False,
        getFocusedFormCaption=lambda: "Browser",
    )
    midi = SimpleNamespace(
        FPT_Up=UP, FPT_Down=DOWN, FPT_ItemMenu=ITEM_MENU, PME_System=1, PME_FromMIDI=2,
        widBrowser=4, CT_AutoClip=5,
    )

    def param_names(index, slot):
        if slot == -1:
            return channel_params.get(index, [])
        return slots[index, slot][1]

    plugins = SimpleNamespace(
        isValid=lambda index, slot, use_global: (
            index in (1, 2) if slot == -1 else (index, slot) in valid_slots
        ),
        getParamCount=lambda index, slot, use_global: len(param_names(index, slot)),
        getParamName=lambda param, index, slot, use_global: param_names(index, slot)[param],
        getParamValue=lambda param, index, slot, use_global: 0.25,
        getPluginName=lambda track, slot, user, use_global: slots[track, slot][0],
    )
    channels = SimpleNamespace(
        channelCount=lambda use_global: len(channel_names),
        getChannelName=lambda index, use_global: channel_names[index],
        getChannelType=lambda index, use_global: 5 if index == 3 else 2,
    )
    mixer = SimpleNamespace(trackCount=lambda: 3, getTrackName=lambda index: track_names[index])
    transport = SimpleNamespace(
        globalTransport=lambda *args: setattr(browser, "menu_requests", browser.menu_requests + 1)
    )
    for name, module in dict(
        ui=ui, midi=midi, plugins=plugins, channels=channels, mixer=mixer, transport=transport
    ).items():
        monkeypatch.setitem(sys.modules, name, module)
    spec = importlib.util.spec_from_file_location(
        "links_under_test", ROOT / "fl_controller/mcp_links.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return SimpleNamespace(module=module, browser=browser)


def test_channel_parameter_skips_unnamed_params_and_duplicate_channels(fl):
    target = fl.module.dispatch(
        "links.prepare", {"plugin_index": 2, "param_index": 1, "slot_index": -1}
    )
    assert target["param_position"] == 1
    assert target["link_name"] == "Synth - Reso"
    assert target["existing_links"] == 0
    assert fl.browser.focus.caption == "Reso"
    # The focus is under the second "Synth", not the identically named first one.
    generators = fl.browser.roots[0].children[2].children
    assert fl.browser.focus in generators[2].children
    fl.module.dispatch("links.openMenu", {})
    assert fl.browser.menu_requests == 1


def test_effect_parameter_maps_track_and_slot_order(fl):
    target = fl.module.dispatch(
        "links.prepare", {"plugin_index": 2, "param_index": 1, "slot_index": 0}
    )
    assert (target["section"], target["node_position"]) == ("Effects", 1)
    assert target["link_name"] == "EQ - Bus - Freq"
    assert fl.browser.focus.caption == "Freq"
    effects = fl.browser.roots[0].children[1].children
    assert fl.browser.focus in effects[1].children


def test_existing_link_count_and_finish_restore_browser_setting(fl):
    target = fl.module.dispatch(
        "links.prepare", {"plugin_index": 1, "param_index": 0, "slot_index": -1}
    )
    assert target["existing_links"] == 1
    done = fl.module.dispatch(
        "links.finish", {"plugin_index": 1, "param_index": 0, "slot_index": -1}
    )
    assert done["link_count"] == 1 and done["remote_links"] == ["Synth - Cutoff", "Clip target"]
    assert fl.browser.autohide == 1


def test_unnamed_parameter_and_empty_channel_are_rejected(fl):
    with pytest.raises(ValueError, match="no name"):
        fl.module.dispatch("links.prepare", {"plugin_index": 1, "param_index": 1})
    with pytest.raises(ValueError, match="does not host"):
        fl.module.dispatch("links.prepare", {"plugin_index": 0, "param_index": 0})


def test_automation_clips_are_listed_by_channel(fl):
    clips = fl.module.dispatch("links.controllers", {})["automation_clips"]
    assert clips == [{"channel": 3, "name": "Clip"}]


def test_ocr_normalization_tolerates_fl_glyph_confusions():
    clip = "Pro-Q 4 - Lead | Drop Bus - Band 1 Frequency"
    assert links.normalize("Lead I Drop Bus") == links.normalize("Lead | Drop Bus")
    assert links.menu_label("V Link to controller.„") == links.normalize("Link to controller")
    assert links.truncated_match("Pro-Q 4 Lead I Drop Bus Band 1 Frequem.", clip)
    assert not links.truncated_match("Pro-Q 4", clip)
    assert not links.truncated_match("Auto | Lead EQ B3 Freq", "Auto | Lead Shaper Mid Mix")


class FakeMenu:
    """Renders a cyclic popup menu; ui.down() moves the highlight one enabled row."""

    def __init__(self, labels):
        self.labels, self.position, self.open = labels, None, True
        self.keys = []

    def image(self):
        from PIL import Image, ImageDraw

        picture = Image.new("RGB", (120, 20 * len(self.labels)), (200, 200, 200))
        draw = ImageDraw.Draw(picture)
        for row in range(len(self.labels)):
            if row == self.position:
                draw.rectangle((2, row * 20 + 2, 117, row * 20 + 17), fill=(90, 100, 110))
        return picture

    def move(self, steps):
        for _ in range(steps):
            self.position = 0 if self.position is None else (self.position + 1) % len(self.labels)


class FakeConnection:
    def __init__(self, menu):
        self.menu = menu

    def send_command(self, action, params, timeout):
        assert action == "links.menuMove"
        self.menu.move(params["steps"])
        return {"success": True, "popup_open": self.menu.open}


class FakeUI:
    def __init__(self, menu):
        self.menu = menu

    def capture(self, hwnd):
        return self.menu.image()

    def post_key(self, hwnd, key):
        self.menu.keys.append((self.menu.position, key))
        self.menu.open = False

    def wait_closed(self, hwnd):
        assert not self.menu.open


@pytest.fixture
def fake_menu(monkeypatch):
    def install(labels):
        menu = FakeMenu(labels)

        def read(image, box):
            yield menu.labels[box[1] // 20]

        monkeypatch.setattr(links, "_read_texts", read)
        monkeypatch.setattr(links.time, "sleep", lambda seconds: None)
        return menu, links._Menu(FakeConnection(menu), FakeUI(menu), 1)

    return install


def test_menu_select_cycles_once_and_activates_the_unique_match(fake_menu):
    menu, driver = fake_menu(
        ["Edit events", "Create automation clip", "Link to controller...", "Set..."]
    )
    driver.select(lambda text: links.menu_label(text) == links.normalize("Link to controller"), "x")
    assert menu.keys == [(2, links.VK_RETURN)]


def test_menu_select_refuses_ambiguous_or_missing_items(fake_menu):
    menu, driver = fake_menu(["Clip A", "Clip B", "Clip A"])
    with pytest.raises(RuntimeError, match="found 2"):
        driver.select(lambda text: text == "Clip A", "Clip A")
    menu, driver = fake_menu(["Clip A", "Clip B"])
    with pytest.raises(RuntimeError, match="found 0"):
        driver.select(lambda text: text == "Clip C", "Clip C")
    assert menu.keys == []
