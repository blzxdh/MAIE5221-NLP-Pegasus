"""Agent4 本地文件工具：只处理 .md / .txt，路径限定在 filer 的工作区。

负责人：C    类别：[改CAMEL]
参考：CAMEL camel/toolkits/file_toolkit.py 的 FileToolkit
      （read_file / write_to_file / edit_file / glob_files / grep_files / search_files / _create_backup）
我们的改动：去掉 docx / pdf 等格式（课程禁止）；新增 delete_file 且必须经过审批；
            所有路径都经过 Workspace.resolve()；覆盖 / 编辑 / 删除前把旧版本备份到 .backup/
"""
from __future__ import annotations

from pathlib import Path

from ..config import ALLOWED_DOC_SUFFIXES
from ..core.toolkit import MasToolkit
from ..sandbox.policy import Action
from ..sandbox.workspace import SandboxViolation

#: 备份目录（相对工作区根），目录结构与被备份文件一致，例如 notes/a.md -> .backup/notes/a.md
BACKUP_DIR = ".backup"

#: 单个文档允许的最大字节数，防止模型一次写入超大内容
MAX_DOC_BYTES = 1_000_000


class DocFileTools(MasToolkit):
    TOOL_METHODS = ("read_file", "write_file", "edit_file", "delete_file", "list_files")

    def _check_suffix(self, path: str) -> None:
        if Path(path).suffix.lower() not in ALLOWED_DOC_SUFFIXES:
            raise SandboxViolation(f"只允许 {sorted(ALLOWED_DOC_SUFFIXES)} 文件：{path}")

    def _check_size(self, content: str) -> None:
        size = len(content.encode("utf-8"))
        if size > MAX_DOC_BYTES:
            raise SandboxViolation(f"内容过大（{size} 字节），单个文档上限 {MAX_DOC_BYTES} 字节")

    def _backup(self, path: str) -> str | None:
        """把现有内容复制到 .backup/ 下，返回备份的相对路径；文件不存在时返回 None。"""
        source = self.rt.workspace.resolve(path)
        if not source.is_file():
            return None
        rel = source.relative_to(self.rt.workspace.root).as_posix()
        dest = f"{BACKUP_DIR}/{rel}"
        self.rt.workspace.write_text(dest, source.read_text(encoding="utf-8"))
        return dest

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
        """新建或覆盖 .md / .txt 文件；覆盖已有文件前会把旧内容备份到 .backup/。

        Args:
            path: 相对于工作区的路径。
            content: 文件内容。
        """
        try:
            self._check_suffix(path)
            self._check_size(content)
            backup = self._backup(path)
            self.rt.workspace.write_text(path, content)
            if backup:
                return f"已覆盖 {path}（{len(content)} 字符），旧版本备份在 {backup}"
            return f"已创建 {path}（{len(content)} 字符）"
        except Exception as e:
            return f"ERROR: {e}"

    def edit_file(self, path: str, old: str, new: str) -> str:
        """把文件中的 old 文本替换为 new。old 必须恰好出现一次，修改前会备份。

        Args:
            path: 相对于工作区的路径。
            old: 要被替换的原文，必须在文件中恰好出现一次。
            new: 替换后的文本；传空字符串表示删除这段文本。
        """
        try:
            self._check_suffix(path)
            if not old:
                return "ERROR: old 不能为空"
            if not self.rt.workspace.exists(path):
                return f"ERROR: 文件不存在：{path}"
            text = self.rt.workspace.read_text(path)
            count = text.count(old)
            if count == 0:
                return f"ERROR: 在 {path} 中找不到要替换的文本"
            if count > 1:
                return f"ERROR: 要替换的文本在 {path} 中出现 {count} 次，请提供更长的唯一片段"
            updated = text.replace(old, new, 1)
            self._check_size(updated)
            backup = self._backup(path)
            self.rt.workspace.write_text(path, updated)
            return f"已修改 {path}（备份在 {backup}）"
        except Exception as e:
            return f"ERROR: {e}"

    def delete_file(self, path: str) -> str:
        """删除工作区内的文件（需要人类批准），删除前会备份到 .backup/。

        Args:
            path: 相对于工作区的路径。
        """
        try:
            self._check_suffix(path)
            if not self.rt.workspace.exists(path):
                return f"ERROR: 文件不存在：{path}"
            # 审批不通过时 Policy.check 抛 SandboxViolation，文件保持原样
            self.rt.policy.check(Action(self.rt.agent_id, "file_delete", path))
            self._backup(path)
            self.rt.workspace.delete(path)
            return f"已删除 {path}（备份在 {BACKUP_DIR}/{path}）"
        except Exception as e:
            return f"ERROR: {e}"

    def list_files(self, path: str = ".") -> list[str]:
        """列出目录内容；目录以 / 结尾，备份目录 .backup/ 不列出。

        Args:
            path: 相对于工作区的目录路径。
        """
        try:
            entries = self.rt.workspace.list_dir(path)
            # Workspace.list_dir 在 Windows 上返回反斜杠，统一成正斜杠给模型看
            return [
                entry.replace("\\", "/")
                for entry in entries
                if not entry.replace("\\", "/").startswith(f"{BACKUP_DIR}/")
            ]
        except Exception as e:
            return [f"ERROR: {e}"]
