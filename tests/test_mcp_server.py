"""Unit tests for the zero-dependency Skydive Computer Use MCP stdio server."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

from skydive_agent.mcp_server import SERVER_NAME, SkydiveMCPServer


def test_mcp_protocol_initialize_list_and_dry_run_actions() -> None:
    srv = SkydiveMCPServer(dry_run=True)

    init_res = asyncio.run(srv.handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}))
    assert init_res is not None
    assert init_res["result"]["protocolVersion"] == "2025-03-26"
    assert init_res["result"]["serverInfo"]["name"] == SERVER_NAME

    # Notifications (no id) produce no reply
    assert asyncio.run(srv.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"})) is None

    list_res = asyncio.run(srv.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}))
    assert list_res is not None
    tool_names = {t["name"] for t in list_res["result"]["tools"]}
    assert {"computer_screenshot", "computer_action", "computer_open", "computer_delegate"} <= tool_names

    # Multi-line action execution (including drawing primitives) in dry-run mode
    act_res = asyncio.run(
        srv.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "computer_action",
                    "arguments": {
                        "commands": "circle 480 320 30\nellipse 540 320 24 44 0\nclick 100 200",
                        "dry_run": True,
                        "return_screenshot": False,
                    },
                },
            }
        )
    )
    assert act_res is not None
    assert act_res["result"]["isError"] is False
    txt = act_res["result"]["content"][0]["text"]
    assert "circle 480 320 30 -> OK" in txt
    assert "click 100 200 -> OK" in txt

    # Convenience computer_open tool
    open_res = asyncio.run(
        srv.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "computer_open", "arguments": {"url": "https://github.com", "return_screenshot": False}},
            }
        )
    )
    assert open_res is not None
    assert open_res["result"]["isError"] is False
    assert 'open_url "https://github.com" -> OK' in open_res["result"]["content"][0]["text"]


def test_mcp_stdio_subprocess_roundtrip() -> None:
    env = dict(os.environ)
    env["SKYDIVE_MCP_DRY_RUN"] = "1"
    proc = subprocess.Popen(
        [sys.executable, "-m", "skydive_agent.mcp_server"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=env,
    )
    try:
        payload = "\n".join(
            [
                json.dumps({"jsonrpc": "2.0", "id": 10, "method": "initialize", "params": {}}),
                json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                json.dumps({"jsonrpc": "2.0", "id": 11, "method": "tools/list"}),
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 12,
                        "method": "tools/call",
                        "params": {
                            "name": "computer_action",
                            "arguments": {"commands": ['open_app "Safari"'], "return_screenshot": False},
                        },
                    }
                ),
            ]
        ) + "\n"
        out, err = proc.communicate(payload, timeout=10)
        assert proc.returncode == 0, f"stderr={err}"
        lines = [json.loads(ln) for ln in out.splitlines() if ln.strip()]
        assert [r["id"] for r in lines] == [10, 11, 12]
        assert lines[0]["result"]["serverInfo"]["name"] == SERVER_NAME
        assert len(lines[1]["result"]["tools"]) == 4
        assert lines[2]["result"]["isError"] is False
    finally:
        if proc.poll() is None:
            proc.kill()


def test_plugin_bundle_files_valid() -> None:
    root = Path(__file__).resolve().parents[1] / "plugin" / "skydive-computer-use"
    manifest = json.loads((root / "plugin.json").read_text(encoding="utf-8"))
    assert manifest["name"] == "skydive-computer-use"
    assert (root / manifest["logo"]).is_file()
    mcp_cfg = json.loads((root / "mcp_config.json").read_text(encoding="utf-8"))
    assert "skydive-computer-use" in mcp_cfg["mcpServers"]
    assert (root / "skills" / "skydive-computer-use" / "SKILL.md").is_file()
    assert (root / "rules" / "AGENTS.md").is_file()


def test_issue25_windows_stdio_pipe_exits_cleanly_on_eof(monkeypatch) -> None:
    """Issue #25: Windows _serve_stdio reads stdin via asyncio.to_thread(readline) and exits cleanly on EOF."""
    import io
    import skydive_agent.mcp_server as mcp_mod

    payload = (
        "\n".join(
            [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
                json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
                "{not valid json",
            ]
        )
        + "\n"
    ).encode("utf-8")

    class _FakeStdIn:
        def __init__(self, data: bytes) -> None:
            self.buffer = io.BytesIO(data)

    fake_out = io.StringIO()
    monkeypatch.setenv("SKYDIVE_MCP_DRY_RUN", "1")
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "stdin", _FakeStdIn(payload))
    monkeypatch.setattr(sys, "stdout", fake_out)

    async def _run_and_verify() -> None:
        loop = asyncio.get_running_loop()

        async def _forbid_connect_read_pipe(*_a, **_kw):
            raise AssertionError("connect_read_pipe must not be called on win32")

        monkeypatch.setattr(loop, "connect_read_pipe", _forbid_connect_read_pipe)
        await asyncio.wait_for(mcp_mod._serve_stdio(), timeout=3.0)

    asyncio.run(_run_and_verify())

    replies = [json.loads(ln) for ln in fake_out.getvalue().splitlines() if ln.strip()]
    assert len(replies) == 3
    assert replies[0]["id"] == 1 and replies[0]["result"]["serverInfo"]["name"] == SERVER_NAME
    assert replies[1]["id"] == 2 and len(replies[1]["result"]["tools"]) == 4
    assert replies[2]["id"] is None and replies[2]["error"]["code"] == -32700

