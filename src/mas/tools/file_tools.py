"""Agent4 本地文件工具：只处理 .md / .txt，路径限定在 filer 的工作区。

负责人：C    类别：[改CAMEL]
参考：CAMEL camel/toolkits/file_toolkit.py 的 FileToolkit
      （read_file / write_to_file / edit_file / glob_files / grep_files / search_files / _create_backup）
我们的改动：去掉 docx / pdf 等格式（课程禁止）；新增 delete_file 且必须经过审批；
            所有路径都经过 Workspace.resolve()
"""
from __future__ import annotations

from pathlib import Path

from ..config import ALLOWED_DOC_SUFFIXES
from ..core.toolkit import MasToolkit
from ..sandbox.policy import Action
from ..sandbox.workspace import SandboxViolation


class DocFileTools(MasToolkit):
    TOOL_METHODS = ("read_file", "write_file", "edit_file", "delete_file", "list_files")

    def _check_suffix(self, path: str) -> None:
        if Path(path).suffix.lower() not in ALLOWED_DOC_SUFFIXES:
            raise SandboxViolation(f"只允许 {sorted(ALLOWED_DOC_SUFFIXES)} 文件：{path}")

    def read_file(self, path: str) -> str:
        """读取工作区内的 .md / .txt 文件。

        Args:
            path: 相对于工作区的路径。
        """
        try:
            self._check_suffix(path)
            return self.rt.workspace.read_text(path)
        except Exception as e:  # 返回错误字符串，不让异常中断 agent
            return f"ERROR: {e}"

    def write_file(self, path: str, content: str) -> str:
        """新建或覆盖 .md / .txt 文件。

        Args:
            path: 相对于工作区的路径。
            content: 文件内容。
        """
        # TODO(C, 第 1 周)：参照 read_file 实现；覆盖已有文件前先备份到 .backup/
        raise NotImplementedError

    def edit_file(self, path: str, old: str, new: str) -> str:
        """把文件中的 old 文本替换为 new。

        Args:
            path: 相对于工作区的路径。
            old: 要替换的原文。
            new: 替换后的文本。
        """
        # TODO(C, 第 2 周)：old 必须恰好出现一次；先备份
        raise NotImplementedError

    def delete_file(self, path: str) -> str:
        """删除文件（需要人类批准）。

        Args:
            path: 相对于工作区的路径。
        """
        # TODO(C, 第 2 周)：
        #   self.rt.policy.check(Action(self.rt.agent_id, "file_delete", path))
        #   self.rt.workspace.delete(path)
        _ = Action
        raise NotImplementedError

    def list_files(self, path: str = ".") -> list[str]:
        """列出目录内容。

        Args:
            path: 相对于工作区的目录路径。
        """
        # TODO(C, 第 1 周)
        raise NotImplementedError
