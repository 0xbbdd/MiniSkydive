import asyncio
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock


def _client_module():
    path = Path(__file__).resolve().parents[1] / "windows" / "miniskydive_win.py"
    spec = importlib.util.spec_from_file_location("miniskydive_win_reconnect", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_offline_enter_keeps_input_without_queuing_it():
    cls = _client_module().MiniSkydiveWindowsClient
    client = cls.__new__(cls)
    client.out_queue = None
    client.net_loop = Mock()
    client.entry = Mock()
    client.entry.get.return_value = "synthetic user input"
    client._show_caption = Mock()
    client._on_submit_text()
    client.entry.delete.assert_not_called()
    client.net_loop.call_soon_threadsafe.assert_not_called()
    assert "Not sent" in client._show_caption.call_args.args[0]


def test_cross_thread_send_is_bound_to_its_original_connection_queue():
    cls = _client_module().MiniSkydiveWindowsClient
    client = cls.__new__(cls)
    callbacks = []
    client.net_loop = SimpleNamespace(is_closed=lambda: False,
                                      call_soon_threadsafe=lambda *args: callbacks.append(args))
    old = asyncio.Queue()
    client.out_queue = old
    assert client._post_net("json", {"synthetic": "message"})

    # Connection closes before the Tk-thread callback reaches the asyncio loop.
    new = asyncio.Queue()
    client.out_queue = new
    (callback, data), = callbacks
    callback(data)
    assert new.empty()
    assert old.get_nowait() == ("json", {"synthetic": "message"})

def test_clean_disconnect_also_clears_queue_and_backs_off(monkeypatch):
    import queue
    import threading
    import websockets

    module = _client_module()
    client = module.MiniSkydiveWindowsClient.__new__(module.MiniSkydiveWindowsClient)
    client.ws_url = "ws://valid.example/v1/session"
    client.ui_queue, client.stop_flag = queue.Queue(), threading.Event()
    client.out_queue, client.net_loop = None, None
    client.live_on = False
    client.screen_w = client.screen_h = 1
    client._hydrate_saved_settings_to_backend = lambda: None
    intervals = []

    class CleanlyClosingSocket:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def send(self, _data):
            pass

        def __aiter__(self):
            return self

        async def __anext__(self):
            raise StopAsyncIteration

    async def sleep(duration):
        intervals.append(duration)
        client.stop_flag.set()

    monkeypatch.setattr(module, "_ensure_loopback_no_proxy", lambda: None)
    monkeypatch.setattr(websockets, "connect", lambda *_a, **_kw: CleanlyClosingSocket())
    monkeypatch.setattr(module.asyncio, "sleep", sleep)
    asyncio.run(client._network_main())
    assert client.out_queue is None
    assert intervals == [1.5]
    assert list(client.ui_queue.queue)[-1] == ("status", "Reconnecting")
