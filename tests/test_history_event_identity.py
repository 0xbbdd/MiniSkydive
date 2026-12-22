import json

from skydive_agent.context.history_store import HistoryStore


def _events(store):
    return [json.loads(line) for line in store.events_path.read_text(encoding="utf-8").splitlines()]


def test_appended_events_have_stable_unique_ids_across_reopened_store(tmp_path):
    first = HistoryStore(tmp_path, session_id="desktop")
    with first.events_path.open("w", encoding="utf-8") as file:
        file.write('{"idx": 1, "kind": "legacy"}\n')
    first.log_user_input("synthetic first", source="text")
    second = HistoryStore(tmp_path, session_id="desktop")
    second.log_user_input("synthetic second", source="text")

    original, a, b = _events(second)
    assert original == {"idx": 1, "kind": "legacy"}  # Never rewrites old logs.
    assert a["idx"] == b["idx"] == 1
    assert len({a["event_id"], b["event_id"]}) == 2
    assert [event["event_id"] for event in _events(first)[1:]] == [a["event_id"], b["event_id"]]

def test_writer_identity_groups_local_event_numbers_without_ambiguity(tmp_path):
    a = HistoryStore(tmp_path, session_id="desktop")
    b = HistoryStore(tmp_path, session_id="desktop")
    a.log_user_input("A1", source="text")
    b.log_user_input("B1", source="text")
    a.log_user_input("A2", source="text")
    a1, b1, a2 = _events(a)
    assert a1["writer_id"] == a2["writer_id"] != b1["writer_id"]
    assert [e["idx"] for e in (a1, b1, a2)] == [1, 1, 2]
