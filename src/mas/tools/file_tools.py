"""Agent4 本地文件工具：只处理 .md / .txt，路径限定在 filer 的工作区。

负责人：C    类别：[改CAMEL]
参考：CAMEL camel/toolkits/file_toolkit.py 的 FileToolkit
      （read_file / write_to_file / edit_file / glob_files / grep_files / search_files / _create_backup）
我们的改动：去掉 docx / pdf 等格式（课程禁止）；新增 delete_file / make_dir / delete_dir 且删除必须经过审批；
            所有路径都经过 Workspace.resolve()；覆盖 / 编辑 / 删除前把旧版本备份到 .backup/；
            读文件默认截断到 4000 字符；写文件走临时文件 + 原子替换；.backup/ 只读；
            list_files 支持 recursive 递归列出
"""
from __future__ import annotations

import os
from pathlib import Path
import tempfile
import time

from ..config import ALLOWED_DOC_SUFFIXES
from ..core.toolkit import MasToolkit
from ..core.task_context import worker_task
from ..sandbox.policy import Action
from ..sandbox.workspace import SandboxViolation

#: 备份目录（相对工作区根），目录结构与被备份文件一致，例如 notes/a.md -> .backup/notes/a.md
BACKUP_DIR = ".backup"
HANDOFF_DIR = ".handoff"

#: 单个文档允许的最大字节数，防止模型一次写入超大内容
MAX_DOC_BYTES = 1_000_000

#: read_file 默认返回的最大字符数：一份 1 MB 的文档约 25 万 token，不能整份塞进上下文
DEFAULT_READ_CHARS = 4000


class DocFileTools(MasToolkit):
    TOOL_METHODS = ("read_file", "write_file", "edit_file", "delete_file", "list_files",
                    "make_dir", "delete_dir")

    def _check_suffix(self, path: str) -> None:
        if Path(path).suffix.lower() not in ALLOWED_DOC_SUFFIXES:
            raise SandboxViolation(f"只允许 {sorted(ALLOWED_DOC_SUFFIXES)} 文件：{path}")

    def _check_size(self, content: str) -> None:
        size = len(content.encode("utf-8"))
        if size > MAX_DOC_BYTES:
            raise SandboxViolation(f"内容过大（{size} 字节），单个文档上限 {MAX_DOC_BYTES} 字节")

    def _check_not_backup(self, path: str) -> None:
        """备份目录只读：不允许把 .backup/ 当普通文档目录写入、修改或删除。

        读回备份仍然允许（read_file 不调用本方法），这是文档里约定的恢复方式。
        """
        target = self.rt.workspace.resolve(path)
        relative = target.relative_to(self.rt.workspace.root)
        if any(parts and parts[0].casefold() == HANDOFF_DIR for parts in (Path(path).parts, relative.parts)):
            raise SandboxViolation(f"{HANDOFF_DIR}/ 是只读交接目录：{path}")
        # 所有平台统一保留该目录名，兼容 macOS / Windows 的大小写不敏感卷。
        if relative.parts and relative.parts[0].casefold() == BACKUP_DIR.casefold():
            raise SandboxViolation(f"{BACKUP_DIR}/ 是自动备份目录，不允许写入、修改或删除：{path}")

    def _err(self, e: BaseException) -> str:
        """统一错误字符串，并把宿主机绝对路径换成相对路径，避免把本机目录结构喂给模型。"""
        msg = str(e).replace(str(self.rt.workspace.root), ".")
        return f"ERROR: {msg}" if msg else f"ERROR: {type(e).__name__}"

    def _atomic_write(self, path: str, content: str) -> None:
        """先写同目录临时文件再 os.replace，中途中断不会留下半截文档。"""
        target = self.rt.workspace.resolve(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        # 独占创建随机临时文件，避免跟随已有链接，也避免并发写入共用临时文件。
        temporary = tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=target.parent,
            prefix=".mas-write-", suffix=".tmp", delete=False,
        )
        tmp = Path(temporary.name)
        try:
            with temporary as stream:
                stream.write(content)
            for attempt in range(3):
                try:
                    os.replace(tmp, target)
                    break
                except OSError as error:
                    # Windows 并发替换可能短暂拒绝访问；永久错误仍须明确返回失败。
                    if getattr(error, "winerror", None) not in {5, 32, 33} or attempt == 2:
                        raise
                    time.sleep(0.01 * (2 ** attempt))
        finally:
            tmp.unlink(missing_ok=True)

    def _backup(self, path: str) -> str | None:
        """把现有内容复制到 .backup/ 下，返回备份的相对路径；文件不存在时返回 None。"""
        source = self.rt.workspace.resolve(path)
        if not source.is_file():
            return None
        rel = source.relative_to(self.rt.workspace.root).as_posix()
        dest = f"{BACKUP_DIR}/{rel}"
        self._atomic_write(dest, source.read_text(encoding="utf-8"))
        return dest

    def read_file(self, path: str, max_chars: int = DEFAULT_READ_CHARS) -> str:
        """读取工作区内的 .md / .txt 文件，默认最多返回 4000 字符。

        Args:
            path: 相对于工作区的路径。
            max_chars: 最多返回的字符数；超出时截断并标注全文长度。传 0 表示返回全文。
        """
        try:
            self._check_suffix(path)
            if path.startswith(f"{HANDOFF_DIR}/"):
                identity = worker_task.get()
                text = dict(identity.documents).get(path) if identity else None
                if text is None:
                    return f"ERROR: 本任务没有交接文件：{path}"
            else:
                if not self.rt.workspace.exists(path):
                    return f"ERROR: 文件不存在：{path}"
                text = self.rt.workspace.read_text(path)
            if max_chars > 0 and len(text) > max_chars:
                return (
                    f"{text[:max_chars]}\n\n"
                    f"…[已截断：全文共 {len(text)} 字符，本次只返回前 {max_chars} 字符；"
                    f"需要更多内容请传入更大的 max_chars]"
                )
            return text
        except Exception as e:  # 返回错误字符串，不让异常中断 agent
            return self._err(e)

    def write_file(self, path: str, content: str) -> str:
        """新建或覆盖 .md / .txt 文件；覆盖前把旧内容备份到 .backup/，写入是原子的。

        Args:
            path: 相对于工作区的路径。
            content: 文件内容。
        """
        try:
            self._check_suffix(path)
            self._check_not_backup(path)
            self._check_size(content)
            backup = self._backup(path)
            self._atomic_write(path, content)
            if backup:
                return f"已覆盖 {path}（{len(content)} 字符），旧版本备份在 {backup}"
            return f"已创建 {path}（{len(content)} 字符）"
        except Exception as e:
            return self._err(e)

    def edit_file(self, path: str, old: str, new: str) -> str:
        """把文件中的 old 文本替换为 new。old 必须恰好出现一次，修改前会备份。

        Args:
            path: 相对于工作区的路径。
            old: 要被替换的原文，必须在文件中恰好出现一次。
            new: 替换后的文本；传空字符串表示删除这段文本。
        """
        try:
            self._check_suffix(path)
            self._check_not_backup(path)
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
            self._atomic_write(path, updated)
            return f"已修改 {path}（备份在 {backup}）"
        except Exception as e:
            return self._err(e)

    def delete_file(self, path: str) -> str:
        """删除工作区内的文件（需要人类批准），删除前会备份到 .backup/。

        Args:
            path: 相对于工作区的路径。
        """
        try:
            self._check_suffix(path)
            self._check_not_backup(path)
            if not self.rt.workspace.exists(path):
                return f"ERROR: 文件不存在：{path}"
            # 审批不通过时 Policy.check 抛 SandboxViolation，文件保持原样
            self.rt.policy.check(Action(self.rt.agent_id, "file_delete", path))
            self._backup(path)
            self.rt.workspace.delete(path)
            return f"已删除 {path}（备份在 {BACKUP_DIR}/{path}）"
        except Exception as e:
            return self._err(e)

    def list_files(self, path: str = ".", recursive: bool = False) -> list[str]:
        """列出目录内容；目录以 / 结尾，备份目录 .backup/ 不列出。

        Args:
            path: 相对于工作区的目录路径。
            recursive: 为 True 时递归列出所有层级的文件和子目录。
        """
        try:
            root = self.rt.workspace.resolve(path)
            if recursive:
                if not root.is_dir():
                    return [f"ERROR: 不是目录：{path}"]
                visible = []
                for item in sorted(root.rglob("*")):
                    if item.is_symlink():  # 不跟随工作区里的链接，避免越界
                        continue
                    relative = item.relative_to(self.rt.workspace.root)
                    if BACKUP_DIR.casefold() in [part.casefold() for part in relative.parts]:
                        continue
                    visible.append(relative.as_posix() + ("/" if item.is_dir() else ""))
                return visible
            entries = self.rt.workspace.list_dir(path)
            # Workspace.list_dir 在 Windows 上返回反斜杠，统一成正斜杠给模型看
            visible = []
            for entry in entries:
                entry = entry.replace("\\", "/")
                if entry.split("/", 1)[0].casefold() != BACKUP_DIR.casefold():
                    visible.append(entry)
            return visible
        except Exception as e:
            return [self._err(e)]

    def make_dir(self, path: str) -> str:
        """创建一个目录（可含多级父目录），用于整理工作区；.backup/ 下不允许创建。

        Args:
            path: 相对于工作区的目录路径，例如 notes/2026。
        """
        try:
            self._check_not_backup(path)
            target = self.rt.workspace.resolve(path)
            if target.is_dir():
                return f"目录已存在：{path}"
            if target.exists():
                return f"ERROR: 已存在同名文件，无法创建目录：{path}"
            target.mkdir(parents=True)
            return f"已创建目录 {path}"
        except Exception as e:
            return self._err(e)

    def delete_dir(self, path: str) -> str:
        """删除一个空目录（需要人类批准）；非空目录不会被删除，.backup/ 下不允许删除。

        Args:
            path: 相对于工作区的目录路径。
        """
        try:
            self._check_not_backup(path)
            target = self.rt.workspace.resolve(path)
            if target == self.rt.workspace.root:
                return "ERROR: 不能删除工作区根目录"
            if not target.exists():
                return f"ERROR: 目录不存在：{path}"
            if not target.is_dir():
                return f"ERROR: 不是目录：{path}"
            if any(target.iterdir()):
                return f"ERROR: 目录非空，只能删除空目录：{path}"
            # 审批不通过时 Policy.check 抛 SandboxViolation，目录保持原样
            self.rt.policy.check(Action(self.rt.agent_id, "file_delete", path))
            target.rmdir()
            return f"已删除目录 {path}"
        except Exception as e:
            return self._err(e)
