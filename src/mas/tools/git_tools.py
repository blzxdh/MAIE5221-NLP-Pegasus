"""Agent3 Git 工具：本地 commit / push。

负责人：D    类别：[自研]
参考：CAMEL camel/toolkits/github_toolkit.py 的 GitHubToolkit
      （只参考结构；它只提供 PR / issue / 读文件等远程操作，没有本地 commit / push）
要求：git push 前必须经过审批；GITHUB_TOKEN 只注入 coder 的执行环境（见 configs/agents.yaml）
"""
from __future__ import annotations

from ..core.toolkit import MasToolkit
from ..sandbox.policy import Action


class GitTools(MasToolkit):
    TOOL_METHODS = ("git_status", "git_init", "git_commit", "git_push", "git_log")

    def _git(self, args: str) -> str:
        r = self.rt.executor.run(f"git {args}")
        return (r.stdout + r.stderr).strip() or f"exit_code={r.exit_code}"

    def git_status(self, repo: str = ".") -> str:
        """查看仓库状态。

        Args:
            repo: 工作区内的仓库目录。
        """
        try:
            self.rt.workspace.resolve(repo)
            return self._git(f"-C {repo} status --short --branch")
        except Exception as e:
            return f"ERROR: {e}"

    def git_init(self, repo: str = ".") -> str:
        """初始化仓库。

        Args:
            repo: 工作区内的目录。
        """
        # TODO(D, 第 1 周)
        raise NotImplementedError

    def git_commit(self, message: str, repo: str = ".", add_all: bool = True) -> str:
        """提交修改。

        Args:
            message: 提交信息。
            repo: 工作区内的仓库目录。
            add_all: 是否先 git add -A。
        """
        # TODO(D, 第 2 周)：注意设置 user.name / user.email（agent 专用身份）
        raise NotImplementedError

    def git_push(self, remote: str = "origin", branch: str = "main", repo: str = ".") -> str:
        """推送到远程仓库（需要人类批准）。

        Args:
            remote: 远程名。
            branch: 分支名。
            repo: 工作区内的仓库目录。
        """
        # TODO(D, 第 3 周)：
        #   self.rt.policy.check(Action(self.rt.agent_id, "git_push", f"{remote} {branch}"))
        #   用 GITHUB_TOKEN 配置凭据（不要写进日志、不要写进 .git/config 明文）
        _ = Action
        raise NotImplementedError

    def git_log(self, n: int = 5, repo: str = ".") -> str:
        """查看最近的提交。

        Args:
            n: 条数。
            repo: 工作区内的仓库目录。
        """
        # TODO(D, 第 1 周)
        raise NotImplementedError
