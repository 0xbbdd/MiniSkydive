"""Tests for redesigned Linux UI i18n, theme renderers, settings persistence, and task history."""
from __future__ import annotations

import queue
import sys
import threading
from pathlib import Path
from typing import Any
from unittest.mock import Mock, call

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from linux import miniskydive_linux, ui_components, ui_i18n, ui_theme


def test_linux_i18n_key_parity_and_resolution(monkeypatch: Any) -> None:
    en_keys = set(ui_i18n.STRINGS["en"].keys())
    zh_keys = set(ui_i18n.STRINGS["zh-CN"].keys())
    assert en_keys == zh_keys, f"i18n key mismatch: only_en={en_keys - zh_keys}, only_zh={zh_keys - en_keys}"

    assert ui_i18n.resolve_language("en") == "en"
    assert ui_i18n.resolve_language("zh-CN") == "zh-CN"
    assert ui_i18n.resolve_language("zh") == "zh-CN"
    assert ui_i18n.resolve_language("unknown") == "en"

    for key in ("LC_ALL", "LC_MESSAGES", "LANGUAGE", "LANG"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("LANG", "zh_CN.UTF-8")
    assert ui_i18n.resolve_language("auto") == "zh-CN"
    monkeypatch.setenv("LANG", "en_US.UTF-8")
    assert ui_i18n.resolve_language("auto") == "en"

    assert ui_i18n.tr("en", "tab_general") == "General"
    assert ui_i18n.tr("zh-CN", "tab_general") == "通用"
    assert ui_i18n.tr("zh-CN", "hist_count", n=5) == "会话任务（5）"
    assert ui_i18n.status_label_text("zh-CN", "Listening") == "监听中"
    assert ui_i18n.status_label_text("en", "working") == "ACTION"
    assert ui_i18n.status_label_text("zh-CN", "Reconnecting") == "重连中"


def test_linux_theme_detection_palettes_and_renderers(monkeypatch: Any) -> None:
    dark = ui_theme.get_palette("dark")
    light = ui_theme.get_palette("light")
    assert set(dark.keys()) == set(light.keys())
    assert dark["accent"] == "#6366F1"
    assert light["accent"] == "#4F46E5"
    assert dark["sky"] == "#22D3EE"
    assert light["sky"] == "#06B6D4"

    # Real detect_linux_theme() parses gsettings color-scheme output
    monkeypatch.setattr(ui_theme.sys, "platform", "linux")
    monkeypatch.setattr(ui_theme.shutil, "which", lambda name: "/usr/bin/gsettings" if name == "gsettings" else None)
    monkeypatch.setattr(
        ui_theme.subprocess,
        "run",
        lambda *_a, **_kw: Mock(returncode=0, stdout="'prefer-light'\n"),
    )
    assert ui_theme.detect_linux_theme() == "light"
    monkeypatch.setattr(
        ui_theme.subprocess,
        "run",
        lambda *_a, **_kw: Mock(returncode=0, stdout="'prefer-dark'\n"),
    )
    assert ui_theme.detect_linux_theme() == "dark"

    # Auto theme resolution honors detect_linux_theme()
    monkeypatch.setattr(ui_theme, "detect_linux_theme", lambda: "light")
    assert ui_theme.resolve_theme("auto") == "light"
    monkeypatch.setattr(ui_theme, "detect_linux_theme", lambda: "dark")
    assert ui_theme.resolve_theme("auto") == "dark"

    for scale in (1.0, 1.25, 1.5, 2.0):
        w, h = round(560 * scale), round(52 * scale)
        panel = ui_theme.rounded(
            w, h, h // 2, dark["bar_bg"], edge=(dark["accent"], dark["sky"]), stroke=1.5 * scale
        )
        assert panel.size == (w, h) and panel.mode == "RGBA"
        assert panel.getpixel((0, 0))[3] == 0
        assert panel.getpixel((w // 2, h // 2)) == ui_theme.hex_to_rgba(dark["bar_bg"])

        sw = ui_theme.render_switch(
            int(36 * scale),
            int(20 * scale),
            is_on=True,
            accent_hex=dark["green"],
            off_hex=dark["switch_off"],
            bg_hex=dark["card_bg"],
        )
        assert sw.mode == "RGBA"

        orb = ui_theme.render_status_orb(int(26 * scale), done=False)
        orb_done = ui_theme.render_status_orb(int(26 * scale), done=True)
        assert orb.mode == "RGBA" and orb_done.mode == "RGBA"

        for icon_name in ("pen", "key", "list", "gear", "history", "rerun", "lock", "send", "stop", "waveform", "mic_off", "keyboard", "close"):
            badge = ui_theme.render_icon(icon_name, int(20 * scale), "#FFFFFF")
            assert badge.size == (int(20 * scale), int(20 * scale))

    logo = ui_theme.load_brand_logo(32)
    assert logo.size == (32, 32) and logo.mode == "RGBA"


def test_linux_language_theme_and_task_history_state(tmp_path: Path, monkeypatch: Any) -> None:
    fake_settings = tmp_path / "settings.json"
    monkeypatch.setattr(miniskydive_linux, "_linux_settings_path", lambda: fake_settings)

    client = miniskydive_linux.MiniSkydiveLinuxClient.__new__(miniskydive_linux.MiniSkydiveLinuxClient)
    client._rich_ui = False
    client._save_settings_fn = miniskydive_linux._save_linux_settings
    client._load_settings_fn = miniskydive_linux._load_saved_linux_settings
    client.ui_language_pref = "en"
    client.theme_pref = "dark"
    client.tasks_history = []

    client.set_ui_language("zh-CN")
    client.set_theme("light")
    saved = miniskydive_linux._load_saved_linux_settings()
    assert saved["ui_language"] == "zh-CN"
    assert saved["theme"] == "light"
    assert client._t("btn_save_apply") == "保存并应用"
    assert client._palette()["win_bg"] == ui_theme.PALETTES["light"]["win_bg"]

    client._record_task("Run pytest", state="active", note="starting")
    client._record_task("Run pytest", state="done", note="42 passed")
    assert len(client.tasks_history) == 1
    assert client.tasks_history[0]["state"] == "done"
    assert client.tasks_history[0]["notes"] == ["starting", "42 passed"]


def test_linux_activity_tracks_server_ids_and_snapshots_without_duplicate_notes() -> None:
    client = miniskydive_linux.MiniSkydiveLinuxClient.__new__(miniskydive_linux.MiniSkydiveLinuxClient)
    client.tasks_history = []
    client._record_task("Review", task_id="a", notes=["first"])
    client._record_task("Review", task_id="b")
    for _ in range(2):
        client._record_task("Review", task_id="a", state="done", notes=["first", "second"])
    assert len(client.tasks_history) == 2
    assert client.tasks_history[1]["notes"] == ["first", "second"]
    assert client.tasks_history[1]["state"] == "done"
    assert client.tasks_history[0]["state"] == "active"


def test_linux_rich_status_and_offline_draft() -> None:
    client = miniskydive_linux.MiniSkydiveLinuxClient.__new__(miniskydive_linux.MiniSkydiveLinuxClient)
    client.p = ui_theme.get_palette("light")
    client.ui_language_pref = "en"
    client.live_on = True
    client.tasks_history = []
    assert client._status_visual("Listening")[2:] == (False, True)
    assert client._status_visual("Working")[2:] == (True, True)
    client.live_on = False
    assert client._status_visual("Idle")[0] == "PAUSED"
    client._record_task("Review", task_id="a")
    assert client._status_visual("Idle")[2]
    assert not client._status_visual("Reconnecting")[2]
    client.net_loop = client.out_queue = None
    client._draft = Mock()
    client._draft.get.return_value = "Keep this text"
    client._show_reply_card = Mock()
    client._rich_submit_entry()
    client._draft.set.assert_not_called()
    client._show_reply_card.assert_called_once()


def test_linux_rich_bar_keeps_stop_available_for_backend_phase() -> None:
    client = miniskydive_linux.MiniSkydiveLinuxClient.__new__(miniskydive_linux.MiniSkydiveLinuxClient)
    client.p = ui_theme.get_palette("light")
    client.ui_language_pref = "en"
    client._rich_ui = client.live_on = client._reachable = True
    client.tasks_history = []
    client._redraw_rich_bar = Mock()
    for phase in ("Opening", "Planning", "Tool", "Search"):
        client._apply_status_badge(phase, "Working")
        assert client._status_visual(client.status_label)[2]
    client._apply_status_badge("Listening", "Listening")
    assert not client._status_visual(client.status_label)[2]


def test_linux_reconnect_ends_stale_tasks_and_keeps_sessions_apart() -> None:
    client = miniskydive_linux.MiniSkydiveLinuxClient.__new__(miniskydive_linux.MiniSkydiveLinuxClient)
    client.p = ui_theme.get_palette("light")
    client.ui_language_pref = "en"
    client._rich_ui = client.live_on = client._reachable = True
    client._settings_win = client._history_win = client._active_drawer = None
    client._caption_win = client._reply_win = None
    client.tasks_history = []
    client.ui_queue = queue.Queue()
    client.stop_flag = threading.Event()
    client.root = Mock()
    client._active_ink = []
    client._fallback_label_wins = []
    client._caption_expiry = client._cursor_expiry = client._reply_expiry = 0.0
    client._cursor_visible = False
    for name in ("_redraw_rich_bar", "_tick_rich_waveform", "_clear_rich_caption"):
        setattr(client, name, Mock())

    def recv(*events: tuple[str, Any]) -> None:
        for event in events:
            client.ui_queue.put(event)
        client._ui_tick()

    def task(session: str, tid: str, title: str, state: str = "active") -> tuple[str, dict[str, Any]]:
        return ("task", {"task_id": tid, "title": title, "state": state, "notes": [], "session": session})

    busy = lambda: client._status_visual(client.status_label)[2]  # noqa: E731
    recv(("session_started", "s_old"), task("s_old", "1", "Fill the sheet"), ("status", ("Working", "Working")))
    assert busy()
    recv(("status", ("Reconnecting", "Reconnecting")))
    recv(("session_started", "s_new"), ("status", ("Listening", "Listening")))
    assert not busy()
    assert client.tasks_history[0]["state"] == "stopped"
    assert client.tasks_history[0]["notes"] == [client._t("note_interrupted")]

    recv(task("s_new", "1", "Open the browser"))
    assert [(i["title"], i["state"]) for i in client.tasks_history] == [
        ("Open the browser", "active"),
        ("Fill the sheet", "stopped"),
    ]
    assert busy()
    recv(task("s_new", "1", "Open the browser", state="done"))
    assert not busy()
    assert miniskydive_linux._session_task_id({"task_id": 3}) == "3"
    assert miniskydive_linux._session_task_id({"task_id": ""}) is None


def test_linux_config_validation_and_secret_placeholders() -> None:
    client = miniskydive_linux.MiniSkydiveLinuxClient.__new__(miniskydive_linux.MiniSkydiveLinuxClient)
    client._saving = False
    client._save_settings_fn = Mock()
    client._refresh_form = Mock()
    client._post_config = Mock()
    client._clean_ascii_fn = miniskydive_linux._clean_ascii_field
    client._has_secret = {"token": True, "asr_api_key": True}
    client._form = {}
    for key, value in {
        "capture_jpeg_quality": "96",
        "capture_max_edge": "1280",
        "device_target": "linux",
        "asr_mode": "http",
        "asr_model": "speech",
        "asr_endpoint": "https://example.invalid",
        "token": "",
        "asr_api_key": "",
    }.items():
        client._form[key] = Mock()
        client._form[key].get.return_value = value
    client._save_form()
    assert client._notice == "saved_bad_capture"
    client._save_settings_fn.assert_not_called()
    client._post_config.assert_not_called()
    client._form["capture_jpeg_quality"].get.return_value = "81"
    client._save_form()
    record = client._save_settings_fn.call_args.args[0]
    assert "token" not in record and "asr_api_key" not in record
    payload, target = client._post_config.call_args.args
    assert "token" not in payload and "api_key" not in payload["asr"]
    assert payload["asr"]["model"] == "speech" and target == "linux"
    assert payload["capture"] == {"max_edge": 1280, "jpeg_quality": 81}


def test_linux_tool_spring_settles_and_reverses() -> None:
    spring = ui_components._Spring()
    spring.target = 3.0
    assert spring.advance(0.03)
    assert 0 < spring.value < 3 and spring.speed > 0
    spring.target = 0.0
    for delta in [0.016, 0.033, 0.1] * 8:
        spring.advance(delta)
    assert (spring.value, spring.speed) == (0.0, 0.0)
    assert not spring.advance(0.016)
    spring.target = 2.0
    spring.advance(1.0)
    assert spring.value == 2.0 and spring.speed == 0.0


def test_linux_caption_wrap_and_typography() -> None:
    font = Mock()
    font.getbbox.side_effect = lambda line: (0, 0, len(line), 1)
    wrap = ui_theme._caption_lines
    assert wrap("今天完成了三项任务，明天继续核对。", font, 12) == ["今天完成了三项任务，", "明天继续核对。"]
    assert wrap("Start testing now", font, 10) == ["Start", "testing", "now"]
    assert wrap("A\n\nB", font, 10) == ["A", "", "B"]

    for appearance in ("light", "dark"):
        color = ui_theme.get_palette(appearance)["fg"]
        line = ui_theme.typography("Hello", 16, color, appearance=appearance)
        caption = ui_theme.typography("Hello\nHello", 16, color, appearance=appearance, max_width=line.width)
        assert caption.width == line.width and caption.height > 2 * line.height
        assert caption.getchannel("A").getbbox()


def test_linux_caption_refresh_updates_without_recreating_window(monkeypatch: Any) -> None:
    client = miniskydive_linux.MiniSkydiveLinuxClient.__new__(miniskydive_linux.MiniSkydiveLinuxClient)
    client.theme_pref = "dark"
    client.p = client._palette()
    client._sp = round
    client._bar_w = 560
    client._caption_win = client._reply_win = None
    win = Mock()
    win.winfo_id.return_value = 456
    client._floating_window = Mock(return_value=win)
    client._panel = Mock()
    client._label = Mock()
    client._show_card = Mock()
    client._set_click_through = Mock()
    set_image = Mock()
    monkeypatch.setattr(ui_components, "_set_image", set_image)

    client._show_rich_caption("First")
    assert win.bind.call_args.args[0] == "<Map>"
    win.bind.call_args.args[1](Mock(widget=win))
    first = set_image.call_args.args[1]
    client._show_rich_caption("Second\nLine")
    assert set_image.call_args.args[1].height > first.height
    assert client._caption_text.configure.call_args_list == [call(text="First"), call(text="Second\nLine")]
    client._floating_window.assert_called_once()
    client._set_click_through.assert_called_once_with(456)


def test_linux_permissions_refresh_runs_async_and_updates_cached_state(monkeypatch: Any) -> None:
    sample = {
        "session_type": "wayland",
        "wayland_display": "wayland-0",
        "capture_backend": "portal_screencast",
        "input_backend": "portal_remote_desktop",
        "screen_recording": True,
        "accessibility": True,
    }
    monkeypatch.setattr(ui_components, "check_linux_permissions", lambda: sample)

    client = miniskydive_linux.MiniSkydiveLinuxClient.__new__(miniskydive_linux.MiniSkydiveLinuxClient)
    client.ui_queue = queue.Queue()
    client._cached_linux_perms = None
    client._perms_loading = False
    client._settings_win = object()
    client._settings_tab = "permissions"
    client._draw_settings = Mock()

    client._refresh_linux_permissions()
    kind, cb = client.ui_queue.get(timeout=2.0)
    assert kind == "ui_callback"
    cb()
    assert client._cached_linux_perms == sample
    assert client._perms_loading is False
    client._draw_settings.assert_called_once()


def test_linux_root_configure_syncs_bar_xy_after_wm_move() -> None:
    client = miniskydive_linux.MiniSkydiveLinuxClient.__new__(miniskydive_linux.MiniSkydiveLinuxClient)
    client.root = Mock()
    client.root.winfo_x.return_value = 320
    client.root.winfo_y.return_value = 840
    client._bar_xy = (100, 900)
    client._dragging = False
    client._position_cards = Mock()

    client._on_root_configure(Mock(widget=client.root))
    assert client._bar_xy == (320, 840)
    client._position_cards.assert_called_once()
