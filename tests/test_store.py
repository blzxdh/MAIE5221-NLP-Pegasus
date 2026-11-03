from mas.memory.store import JsonDocStore, JsonlStore


def test_jsonl_append_and_read(tmp_path):
    s = JsonlStore(tmp_path / "a.jsonl")
    s.append({"x": 1, "msg": "中文"})
    s.append({"x": 2})
    assert [r["x"] for r in s.read_all()] == [1, 2]
    assert s.filter(x=2) == [{"x": 2}]


def test_jsonl_skips_corrupted_line(tmp_path):
    p = tmp_path / "a.jsonl"
    p.write_text('{"x": 1}\n{broken\n{"x": 3}\n', encoding="utf-8")
    assert [r["x"] for r in JsonlStore(p).read_all()] == [1, 3]


def test_doc_store_atomic_save(tmp_path):
    s = JsonDocStore(tmp_path / "l.json", default=[])
    assert s.load() == []
    s.save([{"a": 1}])
    assert s.load() == [{"a": 1}]
    assert not list(tmp_path.glob("*.tmp"))
