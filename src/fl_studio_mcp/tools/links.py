"""Link plugin parameters to internal controllers such as automation clips."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fl_studio_mcp.utils.connection import get_connection

if TYPE_CHECKING:
    from fastmcp import FastMCP


def register_link_tools(mcp: FastMCP) -> None:
    @mcp.tool()
    def fl_link_param_to_controller(
        plugin_index: int,
        param_index: int,
        controller: str,
        slot_index: int = -1,
    ) -> dict:
        """Link a plugin parameter to an internal controller (FL's "Link to controller").

        Typical use: make several knobs follow one automation clip. plugin_index is
        the global channel index (slot_index=-1) or the Mixer track for an effect in
        slot_index 0..9; param_index is as in fl_get_plugin_params. controller is the
        internal controller's exact name as FL lists it, usually an automation clip's
        channel name. The default 1:1 mapping is used, and an existing link on the
        parameter is replaced.

        FL's API cannot create links, so this goes through Browser > Current project
        and the Remote control settings dialog using window messages only: it never
        moves the mouse or brings FL to the front, but FL must not be minimized.
        Windows, English UI and Windows English OCR are required. status=linked or
        relinked means the link now appears under Browser > Remote control.
        """
        from fl_studio_mcp.utils.controller_links import link_parameter

        try:
            return link_parameter(
                get_connection(), plugin_index, param_index, controller, slot_index
            )
        except (RuntimeError, OSError, ValueError) as exc:
            return {"success": False, "error": str(exc)}

    @mcp.tool()
    def fl_unlink_param_from_controller(
        plugin_index: int,
        param_index: int,
        slot_index: int = -1,
    ) -> dict:
        """Remove a parameter's internal-controller link (sets it to "(none)").

        Same addressing and background-only UI as fl_link_param_to_controller.
        status=unlinked: the link is gone from Browser > Remote control.
        status=not_linked: there was nothing to remove (FL untouched).
        status=internal_controller_cleared: an entry remains, normally a MIDI
        hardware link that this tool does not touch. The parameter keeps the
        value it had when unlinked.
        """
        from fl_studio_mcp.utils.controller_links import unlink_parameter

        try:
            return unlink_parameter(get_connection(), plugin_index, param_index, slot_index)
        except (RuntimeError, OSError, ValueError) as exc:
            return {"success": False, "error": str(exc)}

    @mcp.tool()
    def fl_list_controller_links() -> dict:
        """List every link in Browser > Current project > Remote control.

        Each entry is named after the linked target parameter, for example
        "Chords | Sylenth Layer 01 - FilterCtl Cutoff" or, for effects,
        "Pro-Q 4 - Lead | Drop Bus - Band 1 Frequency". Automation clips appear too,
        because an automation clip is itself linked to its target parameter.
        """
        from fl_studio_mcp.utils.controller_links import list_links

        try:
            return {"links": list_links(get_connection())}
        except (RuntimeError, OSError) as exc:
            return {"success": False, "error": str(exc)}
