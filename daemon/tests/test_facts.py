import json

from stc_robot.app import add_local_facts


def test_facts_are_appended(tmp_path):
    f = tmp_path / "facts.md"
    f.write_text("รองผู้อำนวยการฝ่ายวิชาการ: นายมานิต แต้มแก้ว\n", encoding="utf-8")
    body = json.dumps({"systemInstruction": "base"}).encode()
    out = json.loads(add_local_facts(body, f))
    assert out["systemInstruction"].startswith("base")
    assert "นายมานิต แต้มแก้ว" in out["systemInstruction"]


def test_missing_or_bad_input_passes_through(tmp_path):
    body = json.dumps({"systemInstruction": "base"}).encode()
    assert add_local_facts(body, tmp_path / "none.md") == body
    (tmp_path / "facts.md").write_text("x", encoding="utf-8")
    assert add_local_facts(b"not json", tmp_path / "facts.md") == b"not json"
