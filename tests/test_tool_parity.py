"""Studio's MCP server and the relay Worker's MCP server offer the same tools.

This test writes Studio's tool list to worker/test/studio-tools.json (when it
changed) and fails until that file is committed; the Worker's own test checks
its tools against the same file.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from reachy_studio.mcp_server import build_mcp
from reachy_studio.robot_api import RobotAPI
from reachy_studio.speech import Speech

SNAPSHOT = Path(__file__).resolve().parent.parent / "worker" / "test" / "studio-tools.json"


def studio_tools(config) -> list[dict]:
    mcp = build_mcp(config, RobotAPI(config), Speech(config))
    tools = asyncio.run(mcp.list_tools())
    out = []
    for t in tools:
        schema = t.input_schema or {}
        out.append({
            "name": t.name,
            "params": sorted(schema.get("properties", {})),
            "required": sorted(schema.get("required", [])),
            "readOnly": bool(t.annotations and t.annotations.read_only_hint),
        })
    return out


def test_worker_has_the_same_tools(config):
    tools = studio_tools(config)
    text = json.dumps(tools, indent=2) + "\n"
    if not SNAPSHOT.exists() or SNAPSHOT.read_text() != text:
        SNAPSHOT.write_text(text)
        raise AssertionError(f"Studio's MCP tools changed: updated {SNAPSHOT}; update the Worker "
                             "(worker/src/mcp.ts) to match and commit both")
    assert [t["name"] for t in tools][:3] == ["list_robots", "robot_status", "get_pose"]
