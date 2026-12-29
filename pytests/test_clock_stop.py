import json

from lab import clock_test as c


def test_a_plan_that_is_clearly_no_better_gets_no_more_games(tmp_path, monkeypatch):
    monkeypatch.setattr(c, "FILE", tmp_path / "f.json")
    assert c.chunks(set(), 18)
    row = {"flags": 0, "evidence": -1.0}
    c.FILE.write_text(json.dumps({"3": row, "played_by": {"a": {}}}))
    assert c.chunks(set(), 18)
    c.FILE.write_text(json.dumps({"3": row | {"evidence": -4.97}, "played_by": {"a": {}}}))
    assert c.chunks(set(), 18) == []
    c.FILE.write_text(json.dumps({"3": row | {"flags": 1}}))
    assert c.chunks(set(), 18) == []
