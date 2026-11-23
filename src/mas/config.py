"""全局配置：路径、agent 列表、配置文件加载。

负责人：A    类别：[自研]
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = ROOT / "configs" / "agents.yaml"

AGENT_IDS: tuple[str, ...] = ("planner", "searcher", "coder", "filer")

# 课程要求：文档类输入输出只用 .md / .txt（filer 的文件工具使用）
ALLOWED_DOC_SUFFIXES: frozenset[str] = frozenset({".md", ".txt"})


def data_dir() -> Path:
    """运行数据根目录，可用环境变量 MAS_DATA_DIR 覆盖（测试中会用临时目录）。"""
    return Path(os.getenv("MAS_DATA_DIR", ROOT / "data")).resolve()


def memory_dir(base: Path | None = None) -> Path:
    return (base or data_dir()) / "memory"


def workspace_dir(base: Path | None = None) -> Path:
    return (base or data_dir()) / "workspaces"


def runs_dir(base: Path | None = None) -> Path:
    return (base or data_dir()) / "runs"


@dataclass
class AgentConfig:
    agent_id: str
    role: str
    description: str
    network: bool = False
    needs_sandbox: bool = True
    secrets: list[str] = field(default_factory=list)
    kind: str | None = None
    prompt: str = ""
    required_tools: list[str] = field(default_factory=lambda: ["run_tests"])
    artifact_formats: list[str] = field(default_factory=list)
    require_code_changes: bool = False
    workflow_stage: str | None = None

    def __post_init__(self):
        self.kind = self.kind or self.agent_id
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", self.agent_id):
            raise ValueError(f"无效的 agent_id：{self.agent_id}")
        if self.kind not in AGENT_IDS:
            raise ValueError(f"未知的角色实现：{self.kind}")
        if set(self.artifact_formats) - {".md", ".txt", ".html"}:
            raise ValueError("artifact_formats 只接受 .md、.txt、.html")
        if self.workflow_stage not in {None, "research", "assessment", "delivery"}:
            raise ValueError("workflow_stage 只接受 research、assessment、delivery")


@dataclass
class Settings:
    agents: dict[str, AgentConfig]
    sandbox: dict[str, Any]
    memory: dict[str, Any]


def load_settings(path: Path = CONFIG_PATH) -> Settings:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    agents = {
        aid: AgentConfig(agent_id=aid, **cfg) for aid, cfg in raw["agents"].items()
    }
    return Settings(agents=agents, sandbox=raw.get("sandbox", {}), memory=raw.get("memory", {}))
