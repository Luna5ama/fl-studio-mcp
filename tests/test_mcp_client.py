"""The helper must stop before another operation after a domain failure."""

import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "mcp_cli", Path(__file__).resolve().parents[1] / "scripts" / "mcp_client.py"
)
client = importlib.util.module_from_spec(spec)
spec.loader.exec_module(client)


@pytest.mark.parametrize("payload", [
    {"isError": True},
    {"structuredContent": {"success": False}},
    {"structuredContent": {"connected": False}},
    {"structuredContent": {"error": "No piano roll state"}},
    {"content": [{"type": "text", "text": '{"success":false}'}]},
    {"content": [{"type": "text", "text": "Connection failed: timeout"}]},
])
def test_domain_failure_stops_batch(payload):
    assert client.tool_failed(payload)


def test_saved_result_continues_batch():
    assert not client.tool_failed({"structuredContent": {"success": True, "status": "saved"}})


def test_validate_entire_batch_before_starting_server(tmp_path):
    path = tmp_path / "requests.json"
    path.write_text('[{"tool":"fl_save_project"},{"tool":"fl_save_project","arguments":[]}]')
    with pytest.raises(ValueError, match="arguments"):
        client.read_requests(path)
