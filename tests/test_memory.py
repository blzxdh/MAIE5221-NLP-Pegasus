from mas.memory import MemoryManager


def test_episode_record_and_stats(tmp_path):
    m = MemoryManager("coder", tmp_path)
    ep = m.start_episode("写脚本", task_id="t-1")
    ep.log_action("shell_exec", {"cmd": "python a.py"}, ok=False, output="ModuleNotFoundError")
    m.finish_episode(ep, success=False, error="缺少依赖")
    m.finish_episode(m.start_episode("再写一次"), success=True, result="ok")
    s = m.stats()
    assert s["episodes"] == 2 and s["success_rate"] == 0.5
    assert m.list_episodes()[0].actions[0]["tool"] == "shell_exec"


def test_memory_isolated_per_agent(tmp_path):
    a, b = MemoryManager("coder", tmp_path), MemoryManager("filer", tmp_path)
    a.add_lesson("pip 失败时先检查网络", tags=["pip"])
    assert b.list_lessons() == [] and len(a.list_lessons()) == 1


def test_recall_and_counters(tmp_path):
    m = MemoryManager("coder", tmp_path)
    good = m.add_lesson("pip install 失败时先检查容器网络", tags=["pip", "network"])
    m.add_lesson("markdown 标题使用 #", tags=["markdown"])
    hits = m.recall("pip install requests 报错", k=1)
    assert [h.lesson_id for h in hits] == [good.lesson_id]
    m.finish_episode(m.start_episode("x"), success=True, used_lessons=[good.lesson_id])
    les = m.list_lessons()[0]
    assert (les.use_count, les.success_count) == (1, 1)
    assert "可靠度" in m.format_lessons(hits)


def test_apply_operations(tmp_path):
    m = MemoryManager("coder", tmp_path)
    m.apply_operations([{"op": "ADD", "content": "先跑测试", "tags": ["test"]}])
    lid = m.list_lessons()[0].lesson_id
    m.apply_operations([{"op": "EDIT", "lesson_id": lid, "content": "先跑 pytest"}])
    assert m.list_lessons()[0].content == "先跑 pytest"
    m.apply_operations([{"op": "REMOVE", "lesson_id": lid}])
    assert m.list_lessons() == []
