"""Regression tests for the Linux GTK3/Cairo transparent HUD ink overlay."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from linux.miniskydive_linux import (  # noqa: E402
    MiniSkydiveLinuxClient,
    _HeadlessLinuxTkStub,
    _LinuxInkOverlay,
    _parse_ink_command,
)


def test_parse_ink_command_strokes_markers_and_malformed_points() -> None:
    pen = _parse_ink_command(
        {
            "shape": "pen",
            "color": "coral",
            "ttl_ms": 12000,
            "params": {"norm_points": [[0.1, 0.2], [0.5, 0.5]], "width": 6},
        },
        1920,
        1080,
    )
    assert pen == {
        "op": "stroke",
        "shape": "pen",
        "points": [[192.0, 216.0], [960.0, 540.0]],
        "color": "#FF685C",
        "width": 6.0,
        "alpha": 0.92,
        "ttl_s": 12.0,
    }

    marker = _parse_ink_command(
        {
            "shape": "marker",
            "params": {"points": [[100, 100], [500, 200]], "frame_w": 1000, "frame_h": 1000, "width": 999},
        },
        1920,
        1080,
    )
    assert marker is not None
    assert marker["op"] == "stroke"
    assert marker["shape"] == "marker"
    assert marker["color"] == "#FFB547"
    assert marker["alpha"] == 0.38
    assert marker["width"] == 64.0
    assert marker["points"] == [[192.0, 108.0], [960.0, 216.0]]

    # Malformed point structures return None instead of raising TypeError.
    assert _parse_ink_command({"shape": "pen", "params": {"norm_points": "bad"}}, 1920, 1080) is None
    assert _parse_ink_command({"shape": "pen", "params": {"points": [123, "x"]}}, 1920, 1080) is None
    assert _parse_ink_command({"shape": "pen", "params": {"norm_points": [[0.5, 0.5]]}}, 1920, 1080) is None


def test_linux_client_dispatches_ink_strokes_labels_and_fallback() -> None:
    client = MiniSkydiveLinuxClient(
        "ws://127.0.0.1:8790/v1/session",
        tk_module=_HeadlessLinuxTkStub,
        owns_backend=False,
    )
    try:
        # 1. With active overlay backend: strokes, labels, and clear are forwarded.
        sent: list[dict[str, Any]] = []
        client._ink_overlay.send = lambda cmd: (sent.append(cmd) or True)  # type: ignore[method-assign]
        client.ui_queue.put(
            (
                "ink",
                {
                    "shape": "pen",
                    "color": "sky",
                    "params": {"norm_points": [[0.2, 0.2], [0.4, 0.4]]},
                },
            )
        )
        client.ui_queue.put(
            (
                "ink",
                {
                    "shape": "label",
                    "color": "emerald",
                    "params": {"nx": 0.5, "ny": 0.25, "text": "Save button"},
                },
            )
        )
        client._ui_tick()
        assert [c["op"] for c in sent] == ["stroke", "label"]
        assert client.caption_lbl.get() == ""

        # Clear notifies overlay.
        client.ui_queue.put(("ink", {"shape": "clear", "params": {}}))
        client._ui_tick()
        assert sent[-1] == {"op": "clear"}

        # 2. Without GTK overlay backend: positioned label falls back to positioned Tk window.
        client._ink_overlay.send = lambda _cmd: False  # type: ignore[method-assign]
        client.ui_queue.put(
            (
                "ink",
                {
                    "shape": "label",
                    "color": "rose",
                    "params": {"nx": 0.5, "ny": 0.5, "text": "Here"},
                },
            )
        )
        client._ui_tick()
        assert len(client._positioned_label_wins) == 1
        lw, _ = client._positioned_label_wins[0]
        assert str(lw.config_kwargs.get("geometry", "")).startswith("+")
        client._on_stop_clicked()
        assert client._positioned_label_wins == []
    finally:
        client._quit_app()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux GTK3 ink overlay helper")
def test_linux_ink_overlay_lazy_process_roundtrip(tmp_path: Path, monkeypatch: Any) -> None:
    log_file = tmp_path / "ink_cmds.jsonl"
    helper = tmp_path / "fake_ink_helper.py"
    helper.write_text(
        "import sys\n"
        "sys.stdout.buffer.write(b'INK_OK\\n')\n"
        "sys.stdout.buffer.flush()\n"
        f"out = open({str(log_file)!r}, 'w', encoding='utf-8')\n"
        "for line in sys.stdin:\n"
        "    out.write(line)\n"
        "    out.flush()\n"
        "out.close()\n"
    )
    monkeypatch.setenv("DISPLAY", ":0")
    ov = _LinuxInkOverlay(origin_x=0, origin_y=0, width=1280, height=720, enabled=True, helper=helper)
    ov._find_gtk_python = lambda: sys.executable  # type: ignore[method-assign]
    try:
        # `clear` before any drawing must not spawn the helper process.
        assert ov.send({"op": "clear"}) is True
        assert ov._proc is None
        assert ov.send({"op": "stroke", "points": [[10, 10], [50, 50]], "color": "#FF685C"}) is True
        assert ov._proc is not None
        assert ov.send({"op": "clear"}) is True
    finally:
        ov.close()
    lines = [json.loads(x) for x in log_file.read_text(encoding="utf-8").splitlines() if x.strip()]
    assert [x["op"] for x in lines] == ["stroke", "clear"]


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux GTK3 ink overlay helper")
def test_linux_ink_overlay_startup_timeout_does_not_hang(tmp_path: Path, monkeypatch: Any) -> None:
    hung_helper = tmp_path / "hung_ink_helper.py"
    hung_helper.write_text("import time\ntime.sleep(30)\n")
    monkeypatch.setenv("DISPLAY", ":0")
    ov = _LinuxInkOverlay(
        origin_x=0,
        origin_y=0,
        width=1280,
        height=720,
        enabled=True,
        helper=hung_helper,
        startup_timeout_s=0.15,
    )
    ov._find_gtk_python = lambda: sys.executable  # type: ignore[method-assign]
    t0 = time.monotonic()
    try:
        assert ov.send({"op": "stroke", "points": [[0, 0], [10, 10]], "color": "#FF685C"}) is False
        assert ov._failed is True
        assert ov._proc is None
    finally:
        ov.close()
    assert (time.monotonic() - t0) < 3.0
