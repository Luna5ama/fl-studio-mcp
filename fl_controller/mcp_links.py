"""Structured Browser steps for linking a plugin parameter to an internal controller.

FL's MIDI API has no call that creates an internal-controller link. The Browser's
Current project tree does expose every linkable parameter: Generators lists one
node per channel (global channel order), Effects one node per occupied Mixer slot
(track order, then slot order), and each plugin node lists its named parameters in
parameter-index order. Opening that parameter's item menu reaches FL's own
"Link to controller..." dialog, and Current project > Remote control lists every
existing link by target parameter, which verifies the result without the screen.

The MCP server drives the popup menu and dialog with background window messages;
this module only navigates and reports state through the scripting API.
"""

import channels
import midi
import mixer
import plugins
import transport
import ui

_SECTIONS = {
    "Current project": -101,
    "Effects": -105,
    "Generators": -104,
    "Remote control": -103,
}
_PLUGIN_NODE = -106
_PARAM_NODE = -4
_LINK_NODE = -3
_MAX_NODES = 8192
_state = {}


def _clean(text):
    # FL decorates some captions with private-use glyphs (for example disabled slots).
    return "".join(ch for ch in str(text) if not 0xE000 <= ord(ch) <= 0xF8FF).strip()


def _node():
    return _clean(ui.getFocusedNodeCaption()), ui.getFocusedNodeFileType()


def _focus_browser():
    if "autohide" not in _state:
        _state["autohide"] = ui.isBrowserAutoHide()
    ui.setBrowserAutoHide(0)
    ui.showWindow(midi.widBrowser)
    ui.setFocused(midi.widBrowser)
    if not ui.getFocused(midi.widBrowser):
        raise RuntimeError("FL Browser could not take focus inside FL Studio")


def _down():
    ui.navigateBrowser(midi.FPT_Down, 0)
    return _node()


def _to_current_project():
    """Walk up, collapsing folders. Identical neighbouring captions are legitimate."""
    unchanged = 0
    for _ in range(_MAX_NODES):
        node = _node()
        if node[1] <= -100:
            ui.toggleBrowserNode(0)
        if node == ("Current project", _SECTIONS["Current project"]):
            return
        ui.navigateBrowser(midi.FPT_Up, 0)
        unchanged = unchanged + 1 if _node() == node else 0
        if unchanged > 16:
            break
    raise RuntimeError("Cannot reach Browser > Current project; clear the Browser search field")


def _enter_section(name):
    _focus_browser()
    _to_current_project()
    ui.toggleBrowserNode(1)
    wanted = (name, _SECTIONS[name])
    for _ in range(64):
        node = _down()
        if node == wanted:
            ui.toggleBrowserNode(1)
            return
        if node[1] <= -100:
            ui.toggleBrowserNode(0)
    raise RuntimeError("Browser > Current project has no " + name + " section")


def _children(file_type):
    """Yield consecutive child captions of one type, collapsing folders passed over."""
    for _ in range(_MAX_NODES):
        node = _down()
        if node[1] != file_type:
            return
        if file_type <= -100:
            ui.toggleBrowserNode(0)
        yield node[0]


def _index(value, upper, name):
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < upper:
        raise ValueError(name + " is out of range")
    return value


def _target(params):
    """Resolve the plugin and parameter; return the Browser path and FL's link name."""
    slot = params.get("slot_index", -1)
    if slot == -1:
        index = _index(params.get("plugin_index"), channels.channelCount(True), "plugin_index")
        if not plugins.isValid(index, -1, True):
            raise ValueError("Channel " + str(index) + " does not host a plugin")
        section, position = "Generators", index
        owner = channels.getChannelName(index, True)
        caption = owner
        location = (index, -1)
    else:
        track = _index(params.get("plugin_index"), mixer.trackCount(), "plugin_index")
        slot = _index(slot, 10, "slot_index")
        if not plugins.isValid(track, slot, True):
            raise ValueError("Mixer track " + str(track) + " slot " + str(slot) + " is empty")
        position = 0
        for other_track in range(mixer.trackCount()):
            for other_slot in range(10):
                if (other_track, other_slot) == (track, slot):
                    break
                if plugins.isValid(other_track, other_slot, True):
                    position += 1
            else:
                continue
            break
        section = "Effects"
        name = plugins.getPluginName(track, slot, 1, True)
        owner = name + " - " + mixer.getTrackName(track)
        caption = name + " (" + mixer.getTrackName(track) + ")"
        location = (track, slot)
    count = plugins.getParamCount(location[0], location[1], True)
    param = _index(params.get("param_index"), count, "param_index")
    names = [plugins.getParamName(i, location[0], location[1], True) for i in range(param + 1)]
    param_name = names[param]
    if not param_name.strip():
        raise ValueError("Parameter " + str(param) + " has no name, so FL does not list it")
    return {
        "section": section,
        "node_position": position,
        "node_caption": _clean(caption),
        "param_position": sum(1 for name in names[:param] if name.strip()),
        "param_name": _clean(param_name),
        "link_name": _clean(owner + " - " + param_name),
        "value": plugins.getParamValue(param, location[0], location[1], True),
    }


def _focus_param(target):
    _enter_section(target["section"])
    node = None
    for _ in range(target["node_position"] + 1):
        node = _down()
        if node[1] != _PLUGIN_NODE:
            raise RuntimeError("Browser plugin list ended before the requested plugin")
        ui.toggleBrowserNode(0)
    # Generators captions are "channel (mixer track)"; Effects "plugin (track)".
    if node[0] != target["node_caption"] and not node[0].startswith(target["node_caption"] + " ("):
        raise RuntimeError("Browser plugin node does not match: " + repr(node[0]))
    ui.toggleBrowserNode(1)
    for _ in range(target["param_position"] + 1):
        node = _down()
        if node[1] != _PARAM_NODE:
            raise RuntimeError("Browser parameter list ended before the requested parameter")
    if node[0] != target["param_name"]:
        raise RuntimeError("Browser parameter node does not match: " + repr(node[0]))
    return node


def _remote_links():
    _enter_section("Remote control")
    links = list(_children(_LINK_NODE))
    _to_current_project()
    return links


def dispatch(action, params):
    if not action.startswith("links."):
        return None
    if action == "links.prepare":
        target = _target(params)
        before = _remote_links()
        _focus_param(target)
        target["existing_links"] = before.count(target["link_name"])
        _state["target"] = target
        return target
    if action == "links.openMenu":
        target = _state.get("target")
        if target is None:
            raise RuntimeError("Prepare a parameter before opening its menu")
        if ui.isInPopupMenu():
            raise RuntimeError("Close FL's open popup menu before linking")
        node = _node()
        if node != (target["param_name"], _PARAM_NODE) or not ui.getFocused(midi.widBrowser):
            raise RuntimeError("Browser selection changed; leave the Browser untouched")
        transport.globalTransport(midi.FPT_ItemMenu, 1, midi.PME_System | midi.PME_FromMIDI)
        return {"status": "menu_requested"}
    if action == "links.state":
        return {
            "popup_open": bool(ui.isInPopupMenu()),
            "form_caption": ui.getFocusedFormCaption(),
            "node": list(_node()),
        }
    if action == "links.menuMove":
        if not ui.isInPopupMenu():
            raise RuntimeError("FL popup menu closed")
        steps = params.get("steps", 1)
        if isinstance(steps, bool) or not isinstance(steps, int) or not -512 <= steps <= 512:
            raise ValueError("steps must be an integer in -512..512")
        for _ in range(abs(steps)):
            ui.down() if steps > 0 else ui.up()
        return {"popup_open": bool(ui.isInPopupMenu())}
    if action == "links.closeMenu":
        if ui.isInPopupMenu():
            ui.closeActivePopupMenu()
        return {"popup_open": bool(ui.isInPopupMenu())}
    if action == "links.finish":
        links = _remote_links()
        target = _state.pop("target", None)
        autohide = _state.pop("autohide", None)
        if autohide is not None:
            ui.setBrowserAutoHide(autohide)
        result = {"remote_links": links}
        if target is not None:
            result["link_count"] = links.count(target["link_name"])
            result["value"] = plugins.getParamValue(
                params.get("param_index", 0),
                params.get("plugin_index", 0),
                params.get("slot_index", -1),
                True,
            )
        return result
    if action == "links.list":
        try:
            return {"remote_links": _remote_links()}
        finally:
            autohide = _state.pop("autohide", None)
            if autohide is not None:
                ui.setBrowserAutoHide(autohide)
    if action == "links.controllers":
        return {
            "automation_clips": [
                {"channel": index, "name": channels.getChannelName(index, True)}
                for index in range(channels.channelCount(True))
                if channels.getChannelType(index, True) == midi.CT_AutoClip
            ]
        }
    raise ValueError("Unknown link action: " + action)
