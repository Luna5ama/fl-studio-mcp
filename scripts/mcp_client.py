"""Call the existing FL MCP stdio server through the official Python MCP client.

One invocation owns the mailbox for its entire batch. No desktop input is
implemented here; tools retain their existing server-side guards and limitations.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def exclusive_client():
    """Reject overlapping helper sessions; the server mailbox is process-global."""
    directory = ROOT / ".tmp"
    directory.mkdir(exist_ok=True)
    with (directory / "mcp-client.lock").open("a+b") as lock:
        lock.seek(0)
        if os.name == "nt":
            import msvcrt

            if lock.read(1) == b"":
                lock.write(b"0")
                lock.flush()
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            if os.name == "nt":
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock, fcntl.LOCK_UN)


def read_requests(path):
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(data, list) or not data:
        raise ValueError("Request file must contain a nonempty JSON array")
    for item in data:
        if not isinstance(item, dict) or not isinstance(item.get("tool"), str):
            raise ValueError("Each request requires a tool name")
        if not isinstance(item.get("arguments", {}), dict):
            raise ValueError("Tool arguments must be an object")
    return data


async def run(args):
    requests = read_requests(args.requests) if args.requests else []
    if args.tool:
        requests = [{"tool": args.tool, "arguments": json.loads(args.arguments)}]
    environment = {**os.environ, "PYTHONUNBUFFERED": "1"}
    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-m", "fl_studio_mcp.server"],
        cwd=ROOT,
        env=environment,
    )
    async with stdio_client(parameters) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            await session.initialize()
            if args.list:
                result = await session.list_tools()
                print(result.model_dump_json(by_alias=True), flush=True)
            for request in requests:
                result = await session.call_tool(
                    request["tool"], request.get("arguments", {}),
                    read_timeout_seconds=args.timeout,
                )
                payload = result.model_dump(mode="json", by_alias=True, exclude_none=True)
                print(json.dumps({"tool": request["tool"], "result": payload}), flush=True)
                if tool_failed(payload):
                    return 1
    return 0


def tool_failed(payload):
    """FL tools also report domain failures in successful MCP envelopes."""
    if payload.get("isError"):
        return True
    values = [payload.get("structuredContent")]
    for block in payload.get("content", []):
        if block.get("type") != "text":
            continue
        value = block.get("text", "")
        try:
            values.append(json.loads(value))
        except ValueError:
            if value.startswith(
                ("Error:", "Connection failed:", "Failed to", "Script completion unverified:")
            ):
                return True
    return any(
        isinstance(value, dict)
        and (value.get("success") is False or bool(value.get("error"))
             or value.get("connected") is False)
        for value in values
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--list", action="store_true", help="List tool names and JSON schemas")
    mode.add_argument("--tool", help="Call one registered semantic tool")
    mode.add_argument("--requests", help="JSON array of {tool, arguments}; stops on tool failure")
    parser.add_argument("--arguments", default="{}", help="JSON object for --tool")
    parser.add_argument("--timeout", type=float, default=60, help="MCP timeout per call in seconds")
    args = parser.parse_args()
    try:
        with exclusive_client():
            return asyncio.run(run(args))
    except (OSError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
