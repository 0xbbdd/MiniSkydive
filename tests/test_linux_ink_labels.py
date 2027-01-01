"""Regression tests for Linux HUD ink label parsing, positioning, expiration, and clearing."""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from linux.miniskydive_linux import (  # noqa: E402
    _MAX_POSITIONED_INK_LABELS,
    MiniSkydiveLinuxClient,
    _HeadlessLinuxTkStub,
    _parse_ink_command,
    _resolve_hex_color,
)


def test_resolve_hex_color_validates_palette_and_hex() -> None:
    assert _resolve_hex_color("sky") == "#38BDF8"
    assert _resolve_hex_color("  AMBER ") == "#FFB547"
    assert _resolve_hex_color("#12aBcD") == "#12aBcD"
    assert _resolve_hex_color("#ZZZZZZ") == "#FF685C"
    assert _resolve_hex_color("unknown-color", default="#22D3EE") == "#22D3EE"
    assert _resolve_hex_color(None) == "#FF685C"


def test_parse_ink_command_normalizes_labels_captions_and_clear() -> None:
    assert _parse_ink_command({"shape": "clear"}, 1920, 1080) == {"op": "clear"}

    cap = _parse_ink_command({"shape": "caption", "params": {"text": "  Hello  "}, "ttl_ms": 5000}, 1920, 1080)
    assert cap == {"op": "caption", "text": "Hello", "ttl_ms": 5000}

    # Unpositioned label falls back to bottom caption bar instead of anchoring at (0, 0).
    unpos = _parse_ink_command({"shape": "label", "params": {"text": "Banner"}}, 1920, 1080)
    assert unpos == {"op": "caption", "text": "Banner", "ttl_ms": 10000}

    # Normalized coordinates map directly to screen space.
    norm_lbl = _parse_ink_command(
        {"shape": "label", "color": "mint", "ttl_ms": 6000, "params": {"nx": 0.5, "ny": 0.25, "text": "Submit"}},
        1920,
        1080,
    )
    assert norm_lbl == {
        "op": "label",
        "x": 960,
        "y": 270,
        "text": "Submit",
        "color": "#34D399",
        "bg": True,
        "ttl_s": 6.0,
    }

    # Frame-pixel coordinates rescale to screen space and guard non-numeric values.
    px_lbl = _parse_ink_command(
        {
            "shape": "label",
            "color": "#00FFAA",
            "ttl_ms": "bad",
            "params": {"x": 320, "y": 180, "frame_w": 640, "frame_h": 360, "text": "Click here", "bg": False},
        },
        1920,
        1080,
    )
    assert px_lbl == {
        "op": "label",
        "x": 960,
        "y": 540,
        "text": "Click here",
        "color": "#00FFAA",
        "bg": False,
        "ttl_s": 10.0,
    }

    assert _parse_ink_command({"shape": "label", "params": {"nx": 0.5, "ny": 0.5, "text": "   "}}, 1920, 1080) is None

    # Non-positive frame_w / frame_h falls back to screen dimensions instead of dividing by 1.
    zero_fw = _parse_ink_command(
        {"shape": "label", "params": {"x": 480, "y": 270, "frame_w": 0, "frame_h": -1, "text": "Fallback"}},
        1920,
        1080,
    )
    assert zero_fw is not None and (zero_fw["x"], zero_fw["y"]) == (480, 270)


def test_linux_client_renders_expires_and_clears_positioned_ink_labels() -> None:
    client = MiniSkydiveLinuxClient("ws://127.0.0.1:8765/v1/session", tk_module=_HeadlessLinuxTkStub)
    client.origin_x, client.origin_y, client.screen_w, client.screen_h = (-1920, 0, 1920, 1080)

    # 1. Positioned label opens a borderless topmost window at the multi-monitor negative origin.
    client.ui_queue.put(
        (
            "ink",
            {
                "shape": "label",
                "color": "sky",
                "ttl_ms": 5000,
                "params": {"nx": 0.5, "ny": 0.25, "text": "Target button"},
            },
        )
    )
    client._ui_tick()
    assert len(client._positioned_label_wins) == 1
    win, _exp = client._positioned_label_wins[0]
    assert win.config_kwargs["geometry"] == "-960+270"
    assert win.config_kwargs["highlightbackground"] == "#38BDF8"

    # 2. Expired labels are destroyed on the next UI tick.
    client._positioned_label_wins[0] = (win, time.monotonic() - 1.0)
    client._ui_tick()
    assert client._positioned_label_wins == []

    # 3. `ink.draw` clear and Stop button both clear active positioned labels and caption.
    client.ui_queue.put(
        (
            "ink",
            {
                "shape": "label",
                "color": "amber",
                "ttl_ms": 8000,
                "params": {"nx": 0.2, "ny": 0.3, "text": "Step 1"},
            },
        )
    )
    client._ui_tick()
    assert len(client._positioned_label_wins) == 1

    client.ui_queue.put(("ink", {"shape": "clear"}))
    client._ui_tick()
    assert client._positioned_label_wins == []

    client.ui_queue.put(
        (
            "ink",
            {
                "shape": "label",
                "color": "coral",
                "ttl_ms": 8000,
                "params": {"nx": 0.4, "ny": 0.4, "text": "Step 2"},
            },
        )
    )
    client._ui_tick()
    assert len(client._positioned_label_wins) == 1
    client._on_stop_clicked()
    assert client._positioned_label_wins == []


def test_positioned_label_clamps_by_widget_size_and_caps_window_count() -> None:
    destroyed: list[int] = []

    class _SizedTkStub(_HeadlessLinuxTkStub):
        _seq = 0

        class _SizedWidget(_HeadlessLinuxTkStub._Widget):
            def __init__(self, *_a, **_kw) -> None:
                super().__init__(*_a, **_kw)
                _SizedTkStub._seq += 1
                self.wid = _SizedTkStub._seq

            def winfo_reqwidth(self) -> int:
                return 260

            def winfo_reqheight(self) -> int:
                return 52

            def destroy(self) -> None:
                destroyed.append(self.wid)

        Toplevel = _SizedWidget

    client = MiniSkydiveLinuxClient("ws://127.0.0.1:8765/v1/session", tk_module=_SizedTkStub)
    client.origin_x, client.origin_y, client.screen_w, client.screen_h = (0, 0, 1920, 1080)

    # Wide label anchored at the bottom-right corner stays completely inside screen bounds.
    client.ui_queue.put(
        (
            "ink",
            {
                "shape": "label",
                "color": "sky",
                "ttl_ms": 5000,
                "params": {"nx": 1.0, "ny": 1.0, "text": "Long label near edge"},
            },
        )
    )
    client._ui_tick()
    assert len(client._positioned_label_wins) == 1
    first_win = client._positioned_label_wins[0][0]
    assert first_win.config_kwargs["geometry"] == "+1652+1020"

    # Flooding labels caps active Toplevel count and destroys the oldest evicted window.
    for i in range(_MAX_POSITIONED_INK_LABELS + 2):
        client.ui_queue.put(
            (
                "ink",
                {
                    "shape": "label",
                    "ttl_ms": 5000,
                    "params": {"nx": 0.2, "ny": 0.2, "text": f"Item {i}"},
                },
            )
        )
    client._ui_tick()
    assert len(client._positioned_label_wins) == _MAX_POSITIONED_INK_LABELS
    assert first_win.wid in destroyed
