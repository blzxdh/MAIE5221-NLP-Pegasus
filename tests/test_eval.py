from mas.eval.harness import run_eval
from mas.eval.metrics import summarize, to_markdown
from mas.memory import MemoryManager
from mas.config import memory_dir


def test_harness_counts_and_survives_crash():
    def run_fn(tid, text):
        if tid == "b":
            raise RuntimeError("boom")
        return True, "ok"

    r = run_eval([{"id": "a", "task": "x"}, {"id": "b", "task": "y"}], run_fn, run_id="t")
    assert r["tasks"] == 2 and r["completed"] == 1 and r["completion_rate"] == 0.5


def test_summarize():
    m = MemoryManager("coder", memory_dir())
    m.finish_episode(m.start_episode("x"), success=True)
    s = summarize()
    assert s["episodes"] == 1 and s["per_agent"]["coder"]["success_rate"] == 1.0
    assert "coder" in to_markdown(s)
