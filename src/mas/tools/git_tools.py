"""Agent 3 本地 Git 工具。结构参考 CAMEL GitHubToolkit；本地 Git 使用参数数组。"""
from __future__ import annotations

import hashlib
import os
import re
import tempfile
import uuid
from pathlib import Path

from ..core.toolkit import MasToolkit
from ..sandbox import Workspace
from ..sandbox.policy import Action
from .coder_support import CoderSession, SECRET_KEYS, execution_result, fingerprint, snapshot
from .git_transport import GitPushTransport

IGNORE = "\n# MAS task artifacts\n.mas/\n__pycache__/\n.pytest_cache/\n.venv/\n.env\n.env.*\n!.env.example\n*.pem\n*.key\n"
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
GITHUB = re.compile(r"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:\.git)?$")


def check_branch(branch: str) -> str:
    if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]*", branch)
            or any(x in branch for x in ("..", "//", "@{"))
            or branch.endswith(("/", "."))
            or any(p.startswith(".") or p.endswith(".lock") for p in branch.split("/"))):
        raise ValueError("无效分支名")
    return branch


class GitTools(MasToolkit):
    TOOL_METHODS = ("git_status", "git_init", "git_diff", "git_commit", "git_remote",
                    "git_push", "git_log", "git_clone")

    def __init__(self, runtime, session: CoderSession | None = None):
        super().__init__(runtime)
        self.session = session or CoderSession(runtime)

    def _repo(self, repo: str, *, existing: bool = True) -> tuple[Path, str]:
        full = self.rt.workspace.resolve(repo)
        relative = full.relative_to(self.rt.workspace.root)
        if any(p in {".git", ".mas"} or p.startswith(".env") for p in relative.parts):
            raise ValueError("仓库路径不能指向内部目录或凭据文件")
        if existing:
            git = self.rt.workspace.resolve(str(full.relative_to(self.rt.workspace.root) / ".git"))
            if not git.is_dir() or git != full / ".git":
                raise ValueError("需要独立仓库的 .git 目录；不使用父目录仓库或外部 worktree")
        rel = full.relative_to(self.rt.workspace.root).as_posix()
        return full, "./" + rel

    def _git(self, repo: str, args: list[str]):
        _, rel = self._repo(repo)
        return self.rt.executor.run_argv([
            "git", "-c", "core.hooksPath=/dev/null", "-c", "credential.helper=",
            "-c", f"safe.directory={self.rt.executor.path_in_environment(rel)}",
            "-c", "core.fsmonitor=false", "-c", "protocol.ext.allow=never", "-C", rel, *args,
        ])

    def _checked(self, result) -> str:
        if not result.ok:
            raise RuntimeError(f"git exit={result.exit_code}: {result.stderr[-2000:]}")
        return result.stdout

    def git_status(self, repo: str = ".") -> dict:
        """查看工作区内独立仓库的状态。

        Args:
            repo: 仓库的工作区相对路径。
        """
        return self.session.invoke("git_status", {"repo": repo}, lambda: {
            "ok": True, "status": self._checked(self._git(repo, ["status", "--short", "--branch"]))[:6000],
        })

    def git_init(self, repo: str = ".", branch: str = "main") -> dict:
        """初始化独立仓库并设置任务产物 / 密钥忽略规则。

        Args:
            repo: 仓库的工作区相对路径。
            branch: 初始分支名。
        """
        def init():
            check_branch(branch)
            full, rel = self._repo(repo, existing=False)
            full.mkdir(parents=True, exist_ok=True)
            if (full / ".git").exists():
                raise ValueError("仓库已存在，请使用 git_status")
            result = self.rt.executor.run_argv(["git", "-C", rel, "init", "--initial-branch", branch])
            self._checked(result)
            ignore = full / ".gitignore"
            previous = ignore.read_text(encoding="utf-8") if ignore.exists() else ""
            self.rt.workspace.write_text(str(ignore.relative_to(self.rt.workspace.root)), previous + IGNORE)
            return {"ok": True, "repo": rel, "branch": branch}
        return self.session.invoke("git_init", {"repo": repo, "branch": branch}, init)

    def git_diff(self, repo: str = ".", staged: bool = False) -> dict:
        """查看变更，供提交前核对。

        Args:
            repo: 仓库相对路径。
            staged: 是否查看暂存区。
        """
        return self.session.invoke("git_diff", {"repo": repo, "staged": staged}, lambda: {
            "ok": True, "diff": self._checked(self._git(
                repo, ["diff", "--no-ext-diff", "--no-textconv", *(["--cached"] if staged else []), "--"]
            ))[:12000],
        })

    def git_commit(self, message: str, repo: str = ".", add_all: bool = True) -> dict:
        """提交当前修改，拒绝暂存的密钥文件及内部日志。

        Args:
            message: 提交说明，不作为 shell 字符串执行。
            repo: 仓库相对路径。
            add_all: 是否先暂存未忽略的修改。
        """
        def commit():
            if not message.strip() or len(message) > 2000 or "\0" in message:
                raise ValueError("提交说明为空或过长")
            if add_all:
                self._checked(self._git(repo, ["add", "-A", "--", "."]))
            staged = self._checked(self._git(repo, ["diff", "--cached", "--diff-filter=ACMRT", "--name-only", "-z"])).split("\0")
            for name in filter(None, staged):
                parts = Path(name).parts
                if (any(p in {".mas", ".env"} or (p.startswith(".env.") and p != ".env.example")
                        for p in parts) or Path(name).suffix.lower() in {".key", ".pem"}
                        or Path(name).name in {"id_rsa", "id_ed25519"}):
                    raise ValueError("暂存区包含密钥文件或内部日志，请移除后再提交")
                contents = self._checked(self._git(repo, ["show", ":" + name]))
                if any(os.getenv(k) and os.environ[k] in contents for k in SECRET_KEYS):
                    raise ValueError("暂存内容包含当前凭据，拒绝提交")
            name = os.getenv("MAS_GIT_AUTHOR_NAME", "MAS Coder")
            email = os.getenv("MAS_GIT_AUTHOR_EMAIL", "mas-coder@localhost")
            self._checked(self._git(repo, [
                "-c", f"user.name={name}", "-c", f"user.email={email}",
                "-c", "commit.gpgsign=false", "commit", "-m", message,
            ]))
            sha = self._checked(self._git(repo, ["rev-parse", "HEAD"])).strip()
            subject = self._checked(self._git(repo, ["show", "-s", "--format=%s", sha])).strip()
            return {"ok": True, "commit_sha": sha, "message": subject,
                    "worktree_fingerprint": fingerprint(snapshot(self.rt))}
        return self.session.invoke("git_commit", {"repo": repo, "message": message}, commit)

    def _target(self, url: str, repo: str) -> tuple[str, bool]:
        if not url.strip():
            raise ValueError("remote URL 不能为空")
        if GITHUB.fullmatch(url):
            return url, True
        if ":" in url or "\n" in url or url.startswith("-"):
            raise ValueError("仅支持无凭据 GitHub HTTPS URL 或工作区内的本地 remote")
        full, _ = self._repo(repo)
        target = self.rt.workspace.resolve(str(full.relative_to(self.rt.workspace.root) / url))
        rel = target.relative_to(self.rt.workspace.root).as_posix()
        return self.rt.executor.path_in_environment(rel), False

    def git_remote(self, url: str, remote: str = "origin", repo: str = ".") -> dict:
        """添加或更新 remote，拒绝 URL 中的凭据与外部本地路径。

        Args:
            url: GitHub HTTPS URL，或相对于仓库的工作区内本地路径。
            remote: remote 名称。
            repo: 仓库相对路径。
        """
        def configure():
            if not NAME.fullmatch(remote):
                raise ValueError("无效 remote 名")
            self._target(url, repo)
            names = self._checked(self._git(repo, ["remote"])).splitlines()
            command = ["remote", "set-url", remote, url] if remote in names else ["remote", "add", remote, url]
            self._checked(self._git(repo, command))
            return {"ok": True, "remote": remote, "url": url}
        return self.session.invoke("git_remote", {"repo": repo, "remote": remote, "url": url}, configure)

    def git_push(self, remote: str = "origin", branch: str = "main", repo: str = ".") -> dict:
        """推送固定提交到明确分支，执行前须人类批准；不强推。

        Args:
            remote: 已配置的 remote 名称。
            branch: 待推送的本地与目标分支名。
            repo: 仓库相对路径。
        """
        def push():
            if not NAME.fullmatch(remote):
                raise ValueError("无效 remote 名")
            ref = "refs/heads/" + check_branch(branch)
            urls = self._checked(self._git(repo, ["remote", "get-url", "--push", "--all", remote])).splitlines()
            if len(urls) != 1:
                raise ValueError("push 需要恰好一个明确的 URL")
            target, github = self._target(urls[0], repo)
            sha = self._checked(self._git(repo, ["rev-parse", "--verify", ref])).strip()
            before = fingerprint(snapshot(self.rt))
            if github:
                if not self.rt.policy.cfg.network:
                    raise ValueError("当前策略禁止联网")
                bundle = f".mas/push/{uuid.uuid4().hex}.bundle"
                bundle_file = self.rt.workspace.resolve(bundle)
                bundle_file.parent.mkdir(parents=True, exist_ok=True)
                try:
                    self._checked(self._git(repo, ["bundle", "create",
                        self.rt.executor.path_in_environment(bundle), ref]))
                    if bundle_file.stat().st_size > 64_000_000:
                        raise ValueError("推送 bundle 超过 64MB，需缩小任务仓库")
                    with tempfile.TemporaryDirectory(prefix="mas-git-push-") as temporary:
                        ws = Workspace("sealed", Path(temporary))
                        sealed = ws.resolve("source.bundle")
                        sealed.write_bytes(bundle_file.read_bytes())
                        digest = hashlib.sha256(sealed.read_bytes()).hexdigest()
                        self.rt.policy.check(Action(self.rt.agent_id, "git_push",
                            f"URL={target} commit={sha} target={ref} bundle_sha256={digest}"))
                        transport = GitPushTransport(ws, self.rt.policy,
                            image=self.rt.settings.sandbox.get("image", "maie5221-mas-sandbox:latest"))
                        result = transport.push_approved(target, ref, sha)
                finally:
                    bundle_file.unlink(missing_ok=True)
            else:
                # 执行器根据完整 URL + SHA + ref 进行一次审批，不再额外重复询问。
                result = self._git(repo, ["push", "--porcelain", target, f"{sha}:{ref}"])
            outcome = execution_result(result)
            outcome.update(commit_sha=sha, remote=remote, url=target, branch=branch,
                           worktree_fingerprint=before)
            return outcome
        return self.session.invoke("git_push", {"repo": repo, "remote": remote, "branch": branch}, push)

    def git_log(self, n: int = 5, repo: str = ".") -> dict:
        """读取最近提交。

        Args:
            n: 条数，1 到 50。
            repo: 仓库相对路径。
        """
        def history():
            if not 1 <= n <= 50:
                raise ValueError("n 必须在 1 到 50 之间")
            output = self._checked(self._git(repo, ["log", f"-{n}", "--format=%H%x09%s"]))
            return {"ok": True, "commits": [
                dict(zip(("commit_sha", "message"), line.split("\t", 1))) for line in output.splitlines()
            ]}
        return self.session.invoke("git_log", {"repo": repo, "n": n}, history)

    def git_clone(self, url: str, destination: str) -> dict:
        """克隆公开 GitHub 仓库到工作区；私有仓库认证留给后续扩展。

        Args:
            url: 不含凭据的 GitHub HTTPS URL。
            destination: 尚不存在的工作区相对目录。
        """
        def clone():
            if not GITHUB.fullmatch(url) or not self.rt.policy.cfg.network:
                raise ValueError("需要无凭据的 GitHub HTTPS URL 和联网权限")
            full, rel = self._repo(destination, existing=False)
            if full.exists():
                raise ValueError("目标目录已存在")
            result = self.rt.executor.run_argv([
                "git", "-c", "credential.helper=", "-c", "core.hooksPath=/dev/null",
                "-c", "http.sslVerify=true", "clone", "--", url, rel,
            ])
            self._checked(result)
            ignore = full / ".gitignore"
            previous = ignore.read_text(encoding="utf-8") if ignore.exists() else ""
            self.rt.workspace.write_text(str(ignore.relative_to(self.rt.workspace.root)), previous + IGNORE)
            return {"ok": True, "repo": rel, "url": url}
        return self.session.invoke("git_clone", {"url": url, "destination": destination}, clone)
