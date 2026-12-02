import json

from stc_robot.convlog import ConversationLog


def test_writes_known_entries_and_drops_the_rest(tmp_path):
    log = ConversationLog(tmp_path)
    log.write({"kind": "user", "session": 3, "text": "ค่าเทอมเท่าไหร่"})
    log.write({"kind": "tool", "session": 3, "name": "get_tuition_fees", "args": {"semester": "2/2569"}})
    log.write({"kind": "nonsense", "text": "x"})
    log.write({"kind": "agent", "text": "x" * 10_000})
    files = list(tmp_path.glob("conversations-*.jsonl"))
    assert len(files) == 1
    rows = [json.loads(line) for line in files[0].read_text(encoding="utf-8").splitlines()]
    assert [r["kind"] for r in rows] == ["user", "tool", "agent"]
    assert rows[1]["args"] == {"semester": "2/2569"}
    assert len(rows[2]["text"]) == 4000


def test_old_days_are_removed(tmp_path):
    (tmp_path / "conversations-2000-01-01.jsonl").write_text("{}\n")
    ConversationLog(tmp_path).write({"kind": "start"})
    assert not (tmp_path / "conversations-2000-01-01.jsonl").exists()
