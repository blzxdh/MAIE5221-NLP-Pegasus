# MAIE5221 Final Project：进化型多智能体协作系统

人类下达高层任务，智能体自主拆解、分工、执行（检索 / 写代码 / Git / 文件操作），并在每次任务后从成功与失败中积累经验。

调度和部分工具仍待完善。

Agent 3 已实现代码工具、JUnit 测试验收、有界修复、Git commit / 审批 push 和结构化交接。默认 Docker，普通执行不注入凭据。独立运行、无 API 演示和后续对接方式见 [Agent 3 开发说明](docs/AGENT3.md)；执行底座见 [沙箱说明](docs/AGENT3_SANDBOX.md)。

Agent 2（Searcher）和 Agent 4（Filer）已实现联网检索与 `.md` / `.txt` 文件工具：覆盖 / 编辑 / 删除前备份到 `.backup/`、删除需人类审批、按真实工具调用判定成败，见 [Agent 2 / Agent 4 开发说明](docs/AGENT2_AGENT4.md)。

- 底座：[CAMEL-AI](https://github.com/camel-ai/camel) `0.2.90`（只用它的 ChatAgent / Workforce / 部分 Toolkit）
- 模型：**只用 DeepSeek / HKGAI**，禁止 OpenAI / Anthropic
- 记忆：每个 agent 一个目录，全部是本地 JSON
- 沙箱：每个 agent 独立工作目录；只有需要执行代码的 coder 使用独立 Docker 容器

## 快速开始

```bash
python -m venv .venv && source .venv/bin/activate     # Python 3.10–3.14
pip install -e ".[dev]"
cp .env.example .env                                  # 填写 DEEPSEEK_API_KEY
python -m pytest                                      # 离线测试，不需要 API key
python scripts/smoke_deepseek.py                      # 配置 API key 后验证工具调用
mas stats                                             # 查看各 agent 的记忆统计
mas run "搜索 Python 3.13 新特性并整理成 md"            # 端到端（Planner 完成后可用）
```

## 目录结构

```
configs/agents.yaml        每个 agent 的角色、是否联网、可注入的密钥
scripts/smoke_deepseek.py  DeepSeek 工具调用冒烟测试
eval_tasks/                样例任务（JSONL）
src/mas/
  config.py  llm.py        配置、模型创建
  core/                    AgentRuntime、MasAgent（带记忆钩子的 ChatAgent）、MasToolkit
  memory/                  Episode / Lesson、JSON 存储、检索、反思、淘汰
  sandbox/                 Workspace、Policy、LocalExecutor / DockerExecutor、Dockerfile
  orchestration/           Workforce 调度、提示词、HITL、私聊 / 群聊路由
  tools/  agents/          各 agent 的工具与构建函数
  eval/                    指标统计、评测运行器
  main.py                  CLI
tests/                     单元测试（用 CAMEL 的 StubModel，离线运行）
docs/                      模块接口说明
data/                      运行时生成，不入库：memory/<agent>/  workspaces/<agent>/  runs/
```

## 已知的坑（基于 camel-ai 0.2.90 源码核对）

1. **mcp 必须锁定在 2.0 以下**：`mcp` 2.x 会导致 `from camel.agents import ChatAgent` 失败（找不到 FastMCP），`pyproject.toml` 已锁定 `mcp>=1.3.0,<2`。
2. **ChatAgent / Workforce 不传模型时默认使用 OpenAI**（`ModelType.DEFAULT` 是 gpt-4.1-mini），所以必须处处显式传入 `create_model()`。
3. **Workforce 调用的是 `astep()` 而不是 `step()`**，并且会通过 `clone()` 复制 worker；而 `ChatAgent.clone()` 写死了 `ChatAgent(...)`，会丢掉子类和 agent_id。`MasAgent` 已经重写这三个方法，测试 `test_clone_keeps_subclass_and_agent_id` 覆盖了这一点。
4. **CAMEL 读取记忆时不按 agent_id 过滤**，隔离完全依赖"每个 agent 一个目录"。不要让两个 agent 共用同一个记忆文件。

## 文档

- [模块接口](docs/interfaces.md)
- [Agent 2 / Agent 4（Searcher / Filer）](docs/AGENT2_AGENT4.md)
