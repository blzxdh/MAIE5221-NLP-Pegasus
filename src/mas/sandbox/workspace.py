"""Workspace：每个 agent 专属的文件系统，所有路径访问都限制在自己的目录里。

负责人：A    类别：[自研]（体量很小）
参考：CAMEL camel/toolkits/file_toolkit.py 的 FileToolkit._resolve_filepath()
我们的改动：拒绝绝对路径；resolve() 之后再做越界检查，防止 ../ 和符号链接逃逸
"""
from __future__ import annotations

import shutil
from pathlib import Path, PureWindowsPath


class SandboxViolation(PermissionError):
    """越界访问或未获批准的操作。"""


class Workspace:
    def __init__(self, agent_id: str, workspaces_root: Path):
        self.agent_id = agent_id
        self.root = (Path(workspaces_root) / agent_id).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def resolve(self, rel_path: str | Path) -> Path:
        p = Path(rel_path)
        if p.is_absolute() or PureWindowsPath(rel_path).anchor:
            raise SandboxViolation(f"[{self.agent_id}] 只接受相对路径：{rel_path}")
        full = (self.root / p).resolve()  # resolve 会展开符号链接
        if full != self.root and self.root not in full.parents:
            raise SandboxViolation(f"[{self.agent_id}] 路径越界：{rel_path}")
        return full

    # ---- 便捷文件操作（工具层应调用这些方法，而不是直接 open） ----
    def read_text(self, rel_path: str) -> str:
        return self.resolve(rel_path).read_text(encoding="utf-8")

    def write_text(self, rel_path: str, content: str) -> Path:
        p = self.resolve(rel_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return p

    def append_text(self, rel_path: str, content: str) -> Path:
        p = self.resolve(rel_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as f:
            f.write(content)
        return p

    def exists(self, rel_path: str) -> bool:
        return self.resolve(rel_path).exists()

    def list_dir(self, rel_path: str = ".") -> list[str]:
        p = self.resolve(rel_path)
        return sorted(str(c.relative_to(self.root)) + ("/" if c.is_dir() else "") for c in p.iterdir())

    def delete(self, rel_path: str, recursive: bool = False) -> None:
        """危险操作：调用方必须先经过 Policy.check()（HITL 审批）。"""
        p = self.resolve(rel_path)
        if p == self.root:
            raise SandboxViolation("不能删除工作区根目录")
        if p.is_dir():
            if not recursive:
                raise IsADirectoryError(rel_path)
            shutil.rmtree(p)
        else:
            p.unlink()
