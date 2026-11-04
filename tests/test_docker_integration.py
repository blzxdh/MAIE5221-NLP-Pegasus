"""真实容器验证：显式设置 MAS_DOCKER_TESTS=1，且预先启动 Docker / 构建镜像。"""
import os

import pytest

from mas.core import AgentRuntime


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
        result = ex.run("(sleep 3; echo leaked > late.txt) & sleep 30", timeout=1)
        assert result.timed_out and not result.ok
        result = ex.run_argv(["python", "-c", (
            "import time; from pathlib import Path; time.sleep(3); "
            "assert not Path('late.txt').exists(); print('clean restart')"
        )], timeout=10)
        assert result.ok, result.stderr
        assert runtime.workspace.read_text("output.txt") == "done"
