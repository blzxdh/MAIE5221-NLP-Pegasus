"""GitHub 推送专用的一次性凭据容器：只挂载封存的 Git bundle，不挂载工作区。"""
from __future__ import annotations

import os

from ..sandbox.executor import DockerExecutor

# 可信控制代码由应用提供；bundle 只有 Git 对象 / refs，不带源仓库配置和 hooks。
PUSH_SCRIPT = r'''
import os, pathlib, subprocess, sys, tempfile
url, ref, expected = sys.argv[1:]
token = os.environ.get("GITHUB_TOKEN", "")
with tempfile.TemporaryDirectory() as temporary:
    root = pathlib.Path(temporary)
    repo = root / "repo.git"
    askpass = root / "askpass.sh"
    askpass.write_text("#!/bin/sh\ncase \"$1\" in\n*Username*) printf '%s\\n' x-access-token;;\n*Password*) printf '%s\\n' \"$GITHUB_TOKEN\";;\n*) exit 1;;\nesac\n")
    askpass.chmod(0o700)
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_ASKPASS=str(askpass),
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")
    def run(args):
        result = subprocess.run(args, env=env, capture_output=True, text=True)
        if result.returncode:
            output = result.stdout + result.stderr
            print(output.replace(token, "[REDACTED]") if token else output, file=sys.stderr)
            raise SystemExit(result.returncode)
        return result.stdout
    run(["git", "init", "--bare", "--template=", str(repo)])
    git = ["git", "--git-dir=" + str(repo)]
    run(git + ["fetch", "/workspace/source.bundle", ref])
    if run(git + ["rev-parse", "FETCH_HEAD"]).strip() != expected:
        raise SystemExit("sealed bundle commit mismatch")
    output = run(git + ["-c", "core.hooksPath=/dev/null", "-c", "credential.helper=",
        "-c", "http.sslVerify=true", "-c", "http.followRedirects=false",
        "push", "--porcelain", url, expected + ":" + ref])
    print(output.replace(token, "[REDACTED]") if token else output)
'''


class GitPushTransport(DockerExecutor):
    """仅由 GitTools 在批准后使用；不注册为 LLM 工具。"""

    def _container_options(self) -> dict:
        options = super()._container_options()
        options["volumes"][str(self.workspace.root)]["mode"] = "ro"
        options["environment"] = {"GITHUB_TOKEN": os.getenv("GITHUB_TOKEN", "")}
        return options

    def push_approved(self, url: str, ref: str, sha: str, timeout: int = 60):
        try:
            return self._execute(["python", "-c", PUSH_SCRIPT, url, ref, sha], self._timeout(timeout))
        finally:
            self.stop()
