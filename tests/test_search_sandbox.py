"""Search worker boundaries, plus an opt-in test against the real container."""
import json
import os
from pathlib import Path

import pytest

from agent2 import worker
from agent2.history import HistoryStore
from agent2.retrieval import RetrievalAgent
from agent2.search import WebSearchAgent
from mas.core import AgentRuntime
from mas.sandbox.executor import DockerExecutor, ExecResult, LocalExecutor
from mas.tools.search_sandbox import SandboxSearchBackend


class OfflineProvider:
    name, backend, is_mock = "fixture", "fixture", False

    def search(self, query, top_k, timeout):
        return [{"title": "Mars water evidence", "url": f"https://{domain}/paper", "snippet": "Mars water"}
                for domain in ("bad.example", "good.example")][:top_k]


class OfflineFetcher:
    def __init__(self):
        self.calls = []

    def fetch(self, url):
        self.calls.append(url)
        if "bad.example" in url:
            return {"status": "error", "error": {"code": "HTTP_ERROR"}}
        return {"url": url, "final_url": url, "status": "success", "title": "Mars water evidence",
                "text": "Mars water was measured.", "truncated": False, "error": None}


class FakeDocker(DockerExecutor):
    def __init__(self, runtime, callback):
        super().__init__(runtime.workspace, runtime.policy)
        self.callback, self.calls, self.payloads = callback, [], []

    def run_argv(self, args, timeout=None):
        self.calls.append((list(args), timeout))
        assert args[:4] == ["python", "-I", "-m", "agent2.worker"]
        assert args[4] == "--request"
        path = self.workspace.root / args[5]
        self.payloads.append(json.loads(path.read_text()))
        answer = self.callback(self.payloads[-1])
        return answer if isinstance(answer, ExecResult) else ExecResult(0, json.dumps(answer), "", 0.01)

    def stop(self):
        pass


def attach(runtime, callback):
    executor = FakeDocker(runtime, callback)
    runtime._executor = executor
    return executor


@pytest.fixture
def offline_worker(monkeypatch):
    fetcher = OfflineFetcher()
    original = RetrievalAgent
    monkeypatch.setattr(worker, "RetrievalAgent", lambda **kw: original(
        provider=OfflineProvider(), fetcher=fetcher, **kw))
    return fetcher


def test_docker_roundtrip_keeps_partial_evidence_and_failure_observations(tmp_path, offline_worker):
    class History:
        def plan(self, query):
            return {"preferred_domains": ["good.example"], "deprioritized_domains": ["bad.example"]}
    with AgentRuntime("searcher", data_root=tmp_path) as runtime:
        ex = attach(runtime, worker.execute)
        observations = []
        result = SandboxSearchBackend(runtime, History()).run(
            {"task_id": "roundtrip", "query": "Mars water", "top_k": 2}, observations=observations)
        assert result["status"] == "partial_success"
        assert result["results"][0]["final_url"] == "https://good.example/paper"
        assert offline_worker.calls[0] == "https://good.example/paper"
        assert [r["success"] for r in observations] == [True, False]
        assert ex.payloads[0]["budget"] == 58
        assert ex.calls[0][1] == 60
        assert list((runtime.workspace.root / "agent2_requests").iterdir()) == []


def test_request_ids_are_unique_and_query_stays_json_data(tmp_path, offline_worker):
    with AgentRuntime("searcher", data_root=tmp_path) as runtime:
        ex = attach(runtime, worker.execute)
        backend = SandboxSearchBackend(runtime)
        query = 'Mars water; $(touch escaped) "quotes"'
        assert backend.run({"query": query})["status"] == "partial_success"
        assert backend.run({"query": query})["status"] == "partial_success"
        assert ex.payloads[0]["request_id"] != ex.payloads[1]["request_id"]
        assert ex.payloads[0]["task"]["query"] == query
        assert all(query not in arg for call, _ in ex.calls for arg in call)
        assert not runtime.workspace.exists("escaped")


def test_real_history_plan_reaches_worker_without_local_metrics(tmp_path, offline_worker):
    with AgentRuntime("searcher", data_root=tmp_path) as runtime:
        store = HistoryStore(runtime.workspace.root / "memory")
        store.record({"query": "Mars water", "generated_query": "Mars water",
                      "status": "success", "execution_time": 1, "errors": [],
                      "metadata": {"is_mock": False},
                      "sources": [{"source_id": "S1", "url": "https://good.example/paper",
                                   "final_url": "https://good.example/paper"}],
                      "evidence_summary": [{"statement": "Fixture evidence", "citations": ["S1"]}]},
                     [{"url": "https://bad.example/paper", "success": False, "error_code": "TIMEOUT"}])
        assert store.plan("Mars water")["episodes_considered"] == 1
        ex = attach(runtime, worker.execute)
        result = SandboxSearchBackend(runtime, store).run({"query": "Mars water"})
        assert ex.payloads[0]["history_plan"] == {
            "preferred_domains": ["good.example"], "deprioritized_domains": ["bad.example"]}
        assert offline_worker.calls[0] == "https://good.example/paper"
        assert not any(e["code"] == "HISTORY_READ_ERROR" for e in result["errors"])


def test_search_tool_uses_search_mode_and_v10_contract(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, "WebSearchAgent", lambda **kw: WebSearchAgent(OfflineProvider(), **kw))
    with AgentRuntime("searcher", data_root=tmp_path) as runtime:
        ex = attach(runtime, worker.execute)
        result = SandboxSearchBackend(runtime).search({"query": "Mars water", "top_k": 2})
        assert result["schema_version"] == "1.0" and result["status"] == "success"
        assert len(result["results"]) == 2
        assert ex.payloads[0]["mode"] == "search"


def test_ipv6_history_domains_preserve_valid_strategy(tmp_path, offline_worker):
    class IPv6History:
        def plan(self, query):
            return {"preferred_domains": ["2606:4700:4700::1111", "good.example"],
                    "deprioritized_domains": ["bad.example"], "episodes_considered": 2}
    with AgentRuntime("searcher", data_root=tmp_path) as runtime:
        ex = attach(runtime, worker.execute)
        result = SandboxSearchBackend(runtime, IPv6History()).run({"query": "Mars water"})
        assert "2606:4700:4700::1111" in ex.payloads[0]["history_plan"]["preferred_domains"]
        assert offline_worker.calls[0] == "https://good.example/paper"
        assert not any(e["code"] == "HISTORY_READ_ERROR" for e in result["errors"])


@pytest.mark.parametrize("network_field", ["config", "policy"])
def test_network_policy_refuses_before_executor_creation(tmp_path, network_field):
    with AgentRuntime("searcher", data_root=tmp_path) as runtime:
        if network_field == "config":
            runtime.config.network = False
        else:
            runtime.policy.cfg.network = False
        result = SandboxSearchBackend(runtime).run({"query": "Mars"})
        assert result["errors"][0]["code"] == "NETWORK_DISABLED"
        assert runtime._executor is None


@pytest.mark.parametrize("result,code", [
    (ExecResult(-1, "secret stdout", "secret stderr", 1, timed_out=True), "SANDBOX_TIMEOUT"),
    (ExecResult(2, "", "secret traceback", .1), "SANDBOX_WORKER_ERROR"),
    (ExecResult(0, "not JSON", "secret", .1), "INVALID_WORKER_RESPONSE"),
    (ExecResult(0, "x" * 1_000_001, "", .1), "INVALID_WORKER_RESPONSE"),
])
def test_worker_failures_are_safe_and_do_not_fallback(tmp_path, result, code):
    with AgentRuntime("searcher", data_root=tmp_path) as runtime:
        ex = attach(runtime, lambda payload: result)
        response = SandboxSearchBackend(runtime).run({"query": "Mars"})
        assert response["errors"][0]["code"] == code
        assert "secret" not in json.dumps(response)
        assert len(ex.calls) == 1
        assert not response["results"]
        assert list((runtime.workspace.root / "agent2_requests").iterdir()) == []


def test_docker_startup_failure_never_uses_local(tmp_path, monkeypatch):
    monkeypatch.setattr(DockerExecutor, "start", lambda self: (_ for _ in ()).throw(RuntimeError("private socket")))
    monkeypatch.setattr(LocalExecutor, "run_argv", lambda *a, **k: pytest.fail("unexpected fallback"))
    with AgentRuntime("searcher", data_root=tmp_path) as runtime:
        response = SandboxSearchBackend(runtime).run({"query": "Mars"})
        assert response["errors"][0]["code"] == "SANDBOX_UNAVAILABLE"
        assert "private socket" not in json.dumps(response)


def test_mismatched_executor_does_not_run(tmp_path, monkeypatch):
    with AgentRuntime("searcher", data_root=tmp_path) as runtime:
        runtime._executor = LocalExecutor(runtime.workspace, runtime.policy)
        monkeypatch.setattr(runtime._executor, "run_argv", lambda *a, **k: pytest.fail("wrong backend ran"))
        response = SandboxSearchBackend(runtime).run({"query": "Mars"})
        assert response["errors"][0]["code"] == "SANDBOX_CONFIG_ERROR"


@pytest.mark.parametrize("mutate", [
    lambda p: p.update(request_id="0" * 32),
    lambda p: p.update(mode="search"),
    lambda p: p["result"]["results"][0].update(final_url="file:///tmp/private"),
    lambda p: p.update(observations=[{"url": "file:///private", "success": True, "error_code": ""}]),
])
def test_response_identity_and_content_are_checked(tmp_path, offline_worker, mutate):
    def altered(payload):
        output = worker.execute(payload)
        mutate(output)
        return output
    with AgentRuntime("searcher", data_root=tmp_path) as runtime:
        attach(runtime, altered)
        observations = []
        response = SandboxSearchBackend(runtime).run({"query": "Mars"}, observations=observations)
        assert response["errors"][0]["code"] == "INVALID_WORKER_RESPONSE"
        assert observations == []


def test_history_error_preserves_evidence(tmp_path, offline_worker):
    class BadHistory:
        def plan(self, query):
            raise OSError("private path")
    with AgentRuntime("searcher", data_root=tmp_path) as runtime:
        attach(runtime, worker.execute)
        response = SandboxSearchBackend(runtime, BadHistory()).run({"query": "Mars"})
        assert response["results"]
        assert any(error["code"] == "HISTORY_READ_ERROR" for error in response["errors"])
        assert "private path" not in json.dumps(response)


def test_input_directory_symlink_cannot_touch_sibling(tmp_path, make_symlink):
    with AgentRuntime("searcher", data_root=tmp_path) as runtime:
        sibling = tmp_path / "workspaces" / "filer"
        sibling.mkdir()
        (sibling / "private.txt").write_text("preserve")
        make_symlink(runtime.workspace.root / "agent2_requests", sibling, target_is_directory=True)
        ex = attach(runtime, lambda payload: pytest.fail("worker should not run"))
        response = SandboxSearchBackend(runtime).run({"query": "Mars"})
        assert response["status"] == "error"
        assert ex.calls == []
        assert sorted(p.name for p in sibling.iterdir()) == ["private.txt"]
        assert (sibling / "private.txt").read_text() == "preserve"


@pytest.mark.parametrize("path", ["/etc/passwd", "../filer/private.txt", "agent2_requests/../private",
                                  "agent2_requests/" + "a" * 32 + "/request.json/other"])
def test_worker_rejects_unapproved_paths(path):
    with pytest.raises(ValueError):
        worker._request_file(path)


def test_worker_rejects_request_file_symlink(tmp_path, monkeypatch, make_symlink):
    job = tmp_path / "agent2_requests" / ("a" * 32)
    job.mkdir(parents=True)
    private = tmp_path / "private.json"
    private.write_text('{"secret":"fixture"}')
    make_symlink(job / "request.json", private)
    monkeypatch.chdir(tmp_path)
    with pytest.raises((ValueError, OSError)):
        worker._request_file(f"agent2_requests/{'a' * 32}/request.json")


def test_explicit_local_worker_runs_and_blocks_private_address(tmp_path):
    # This starts the real worker subprocess. Numeric loopback resolution does
    # not need external DNS or outbound HTTP; PageFetcher rejects it first.
    with AgentRuntime("searcher", data_root=tmp_path, backend="local") as runtime:
        result = SandboxSearchBackend(runtime).fetch("http://127.0.0.1/private")
        assert result["status"] == "error"
        assert result["error"]["code"] == "BLOCKED_URL"
        assert list((runtime.workspace.root / "agent2_requests").iterdir()) == []


@pytest.mark.skipif(os.getenv("MAS_DOCKER_TESTS") != "1", reason="set MAS_DOCKER_TESTS=1 for real Docker worker")
def test_real_docker_worker_and_agent_isolation(tmp_path, monkeypatch):
    for key in ("DEEPSEEK_API_KEY", "HKGAI_API_KEY", "GITHUB_TOKEN"):
        monkeypatch.setenv(key, "ARTIFICIAL_SECRET")
    sibling = tmp_path / "workspaces" / "filer"
    sibling.mkdir(parents=True)
    (sibling / "private.txt").write_text("ARTIFICIAL_FIXTURE")
    with AgentRuntime("searcher", data_root=tmp_path) as runtime:
        result = SandboxSearchBackend(runtime).fetch("http://127.0.0.1/private")
        assert result["status"] == "error"
        assert result["error"]["code"] == "BLOCKED_URL"
        ex = runtime.executor
        check = ex.run_argv(["python", "-I", "-c", (
            "import os; from pathlib import Path; "
            "assert not Path('/workspace/../filer/private.txt').exists(); "
            "assert not Path('/var/run/docker.sock').exists(); "
            "assert all(k not in os.environ for k in ['DEEPSEEK_API_KEY','HKGAI_API_KEY','GITHUB_TOKEN']); "
            "assert os.getuid()!=0; print('isolated')"
        )])
        assert check.ok and check.stdout.strip() == "isolated"
        ex._container.reload()
        mounts = ex._container.attrs["Mounts"]
        assert [(m["Type"], m["Destination"]) for m in mounts] == [("bind", "/workspace")]
        assert ex._container.attrs["HostConfig"]["NetworkMode"] == "bridge"
