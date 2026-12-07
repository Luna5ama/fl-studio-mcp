"""Regressions from the actual FL26 title/script-menu observations."""

import pytest

from fl_studio_mcp.utils import arrangement_windows, target_notes


class CaptionWindow:
    def children(self, *args, **kwargs):
        return [3]

    def text(self, hwnd):
        return "Piano roll -"

    def rect(self, hwnd):
        return (0, 0, 500, 100)


@pytest.mark.parametrize("text,valid", [
    ("Piano roll - Sampler", True),
    ("Sampler", True),
    ("Piano roll - Sampler #2", False),
])
def test_caption_requires_complete_channel_identity(monkeypatch, text, valid):
    monkeypatch.setattr(arrangement_windows, "_scan", lambda *args: [{"text": text}])
    if valid:
        assert target_notes._piano_caption(CaptionWindow(), 2, "Sampler") == 3
    else:
        with pytest.raises(RuntimeError, match="selector"):
            target_notes._piano_caption(CaptionWindow(), 2, "Sampler")


def test_named_script_is_a_direct_tools_menu_item(monkeypatch):
    actions = []
    monkeypatch.setattr(target_notes, "_piano_forms", lambda windows: [2])
    monkeypatch.setattr(target_notes, "_piano_caption", lambda *args: 3)

    class Windows(CaptionWindow):
        def _check_point(self, hwnd, point):
            assert hwnd == 3

        def click(self, point):
            actions.append("caption_menu")

        def choose_menu(self, value):
            actions.append(value)

    target_notes._launch_named_script(Windows(), "Sampler")
    assert actions == ["caption_menu", "Tools", "ComposeWithLLM"]
