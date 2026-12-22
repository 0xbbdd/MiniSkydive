import importlib.util
import queue
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest


def _client_module():
    path = Path(__file__).resolve().parents[1] / "windows" / "miniskydive_win.py"
    spec = importlib.util.spec_from_file_location("miniskydive_win_stop", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("phase", ["Action", "Planning", "Tool", "Search", "Opening"])
def test_active_backend_phase_keeps_stop_visible(phase):
    module = _client_module()
    client = module.MiniSkydiveWindowsClient.__new__(module.MiniSkydiveWindowsClient)
    client.ui_queue = queue.Queue()
    client.state_lbl, client.dot_lbl, client.stop_btn = Mock(), Mock(), Mock()
    client._cursor_item_ids = []
    client.dpi_scale = 1.0
    client.entry = Mock()
    client.task_active = False
    client.stop_flag = Event()
    client.stop_flag.set()
    client._ink_items, client._caption_ids = [], []

    client.ui_queue.put(("status", ("Working", phase)))
    client._ui_tick()
    client.state_lbl.configure.assert_called_with(text=phase.upper())
    client.stop_btn.pack.assert_called_once()
    assert client.task_active
    client.ui_queue.put(("status", ("Listening", None)))
    client._ui_tick()
    client.stop_btn.pack_forget.assert_called_once()
    assert not client.task_active
