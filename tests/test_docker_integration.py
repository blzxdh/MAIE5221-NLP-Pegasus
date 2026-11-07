"""真实容器验证：显式设置 MAS_DOCKER_TESTS=1，且预先启动 Docker / 构建镜像。"""
import os
import json
from contextlib import closing
from pathlib import Path

import pytest

from mas.core import AgentRuntime
from mas.sandbox.executor import _docker_environment


pytestmark = pytest.mark.skipif(os.getenv("MAS_DOCKER_TESTS") != "1",
                                reason="set MAS_DOCKER_TESTS=1 for real Docker tests")


def test_real_coder_isolation_credentials_and_timeout(tmp_path, monkeypatch):
    sibling = tmp_path / "workspaces" / "filer"
    sibling.mkdir(parents=True)
    (sibling / "private.txt").write_text("ARTIFICIAL_FIXTURE", encoding="utf-8")
    for key in ("GITHUB_TOKEN", "DEEPSEEK_API_KEY", "HKGAI_API_KEY"):
        monkeypatch.setenv(key, "ARTIFICIAL_SECRET")
    with AgentRuntime("coder", data_root=tmp_path) as runtime:
        runtime.workspace.write_text("input.txt", "hello")
        ex = runtime.executor
        result = ex.run_argv(["python", "-c", (
            "import os; from pathlib import Path; "
            "assert Path.cwd() == Path('/workspace'); "
            "assert Path('input.txt').read_text() == 'hello'; "
            "assert not Path('/workspace/../filer/private.txt').exists(); "
            "assert all(k not in os.environ for k in "
            "['GITHUB_TOKEN','DEEPSEEK_API_KEY','HKGAI_API_KEY']); "
            "Path('output.txt').write_text('done'); print('isolated')"
        )])
        assert result.ok, result.stderr
        assert result.stdout.strip() == "isolated"
        assert runtime.workspace.read_text("output.txt") == "done"

        result = ex.run_argv(["python", "-c", "raise SystemExit(7)"])
        assert result.exit_code == 7 and not result.ok

        # 后台进程尝试延时写文件；超时必须销毁整个容器，防止它继续执行。
        previous_container_id = ex._container.id
        result = ex.run("(sleep 3; echo leaked > late.txt) & sleep 30", timeout=1)
        assert result.timed_out and not result.ok
        import docker
        with closing(docker.from_env(environment=_docker_environment())) as client:
            with pytest.raises(docker.errors.NotFound):
                client.containers.get(previous_container_id)
        result = ex.run_argv(["python", "-c", (
            "import time; from pathlib import Path; time.sleep(3); "
            "assert not Path('late.txt').exists(); print('clean restart')"
        )], timeout=10)
        assert result.ok, result.stderr
        assert runtime.workspace.read_text("output.txt") == "done"


def test_real_filer_network_resource_limits_host_isolation_and_cleanup(tmp_path):
    import docker

    secret = tmp_path / "host_fixture.txt"
    secret.write_text("ARTIFICIAL_HOST_FIXTURE", encoding="utf-8")
    with AgentRuntime("filer", data_root=tmp_path) as runtime:
        ex = runtime.executor
        name = ex.container_name
        result = ex.run_argv(["python", "-c", (
            "import json,os,socket,sys; from pathlib import Path; "
            "assert not Path(sys.argv[1]).exists(); "
            "assert not Path('/var/run/docker.sock').exists(); "
            "sock=socket.socket(); sock.settimeout(0.5); "
            "assert sock.connect_ex(('198.51.100.1',443)) != 0; sock.close(); "
            "assert os.getuid() != 0; "
            "Path('own.txt').write_text('own workspace'); "
            "print(json.dumps({'uid':os.getuid(),'network':'blocked'}))"
        ), str(secret)])
        assert result.ok, result.stderr
        assert json.loads(result.stdout)["network"] == "blocked"
        assert runtime.workspace.read_text("own.txt") == "own workspace"
        ex._container.reload()
        config = ex._container.attrs["HostConfig"]
        assert config["NetworkMode"] == "none"
        assert config["Memory"] == 1024 * 1024 * 1024
        assert config["NanoCpus"] == 1_000_000_000
        assert config["PidsLimit"] == 128
        mounts = ex._container.attrs["Mounts"]
        assert [(m["Type"], m["Destination"]) for m in mounts] == [("bind", "/workspace")]
        assert Path(mounts[0]["Source"]).as_posix().endswith(runtime.workspace.root.as_posix())
    with closing(docker.from_env(environment=_docker_environment())) as client:
        with pytest.raises(docker.errors.NotFound):
            client.containers.get(name)


def test_real_concurrent_agents_get_different_containers_and_filesystems(tmp_path):
    with AgentRuntime("filer", data_root=tmp_path) as filer, \
            AgentRuntime("searcher", data_root=tmp_path) as searcher:
        filer.workspace.write_text("private.txt", "PRIVATE_FIXTURE")
        assert filer.executor.container_name != searcher.executor.container_name
        result = searcher.executor.run_argv(["python", "-c", (
            "from pathlib import Path; "
            "assert not Path('private.txt').exists(); "
            "assert not Path('../filer/private.txt').exists(); "
            "Path('searcher.txt').write_text('searcher')"
        )])
        assert result.ok, result.stderr
        assert not filer.workspace.exists("searcher.txt")
        searcher.executor._container.reload()
        assert searcher.executor._container.attrs["HostConfig"]["NetworkMode"] == "bridge"
