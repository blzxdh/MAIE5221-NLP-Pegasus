# MAIE5221 Final Project：进化型多智能体协作系统

人类下达高层任务，智能体自主拆解、分工、执行（检索 / 写代码 / Git / 文件操作），并在每次任务后从成功与失败中积累经验。

调度和部分工具仍待完善。

Agent 3 已实现代码工具、JUnit 测试验收、有界修复、Git commit / 审批 push 和结构化交接，并提供四类固定外部验收、Planner 显式补资料续跑与合作式取消。默认 Docker，普通执行不注入凭据。独立运行见 [Agent 3 开发说明](docs/AGENT3.md)，接口与评测见[固定验收说明](docs/AGENT3_ACCEPTANCE.md)，执行底座见[沙箱说明](docs/AGENT3_SANDBOX.md)。真实模型基线与验证限制见[开发状态](docs/AGENT3_NEXT_STEPS.md)。

Agent 4（Filer）已实现 `.md` / `.txt` 文件工具：覆盖 / 编辑 / 删除前备份到 `.backup/`、删除需人类审批、按真实工具调用判定成败，见 [Agent 4 开发说明](docs/AGENT4.md)。

- 底座：[CAMEL-AI](https://github.com/camel-ai/camel) `0.2.90`（只用它的 ChatAgent / Workforce / 部分 Toolkit）
- 模型：**只用 DeepSeek / HKGAI**，禁止 OpenAI / Anthropic
- 记忆：每个 agent 一个目录，全部是本地 JSON
- 沙箱：每个 agent 独立工作目录 + 独立 Docker 容器

## 快速开始

```bash
python -m venv .venv && source .venv/bin/activate     # Python 3.10–3.14
pip install -e ".[dev]"
cp .env.example .env                                  # 填写 DEEPSEEK_API_KEY
python -m pytest                                      # 离线测试，不需要 API key
python scripts/smoke_deepseek.py                      # 配置 API key 后验证工具调用
mas stats                                             # 查看各 agent 的记忆统计
mas run "搜索 Python 3.13 新特性并整理成 md"            # 端到端（Planner 完成后可用）
mas filer "把会议纪要整理成 notes/summary.md"           # 单独跑 Agent 4，不需要 Planner
mas chat                                              # 交互模式：@agent 私聊，不带 @ 为群聊
```

## 私聊与群聊

在本地 `.env` 或 `.env.pegasus-deepseek` 中填写 `DEEPSEEK_API_KEY`，启动 Docker 并构建项目镜像。
在项目目录的终端运行 `./start-ui`，即可启动 DeepSeek 任务台并自动打开浏览器。
终端会显示任务台的地址，按 Ctrl+C 停止。

也可以在 VS Code 的「运行和调试」选择 **Pegasus · DeepSeek** 后按 F5，或在终端运行
`./start-ui --demo` 体验离线示例。
在左侧粘贴任务描述或载入文本，按 Enter 发送，Shift + Enter 换行。
群聊会按真实执行事件显示 Planner、Coder 和 Filer 的消息，支持 Markdown。
右侧显示拆解进度、审批请求及可预览的工作区文件。
用聊天区顶部的「会话」切换历史记录，也可以新建或重命名。会话保存在 `data/ui/`，
按同一配置重启会打开上次查看的会话，并保留对话、团队和工作区文件。
旧版记录可查看聊天和文件。新版会话支持续聊，包括回答重启前留下的澄清问题。
交付文件会自动保存到 `data/exports/<会话>/round-<轮次>/<角色>/`，预览窗口会显示完整的本机路径。
同名文件的不同轮次各自保存，也可以用界面里的下载按钮另存一份。

真实运行默认使用协调员、代码员和文件员，容器网络关闭。可用 `--team <配置文件>` 更换团队，
用 `--env-file <本地文件>` 选择模型配置、
`--port <端口>` 换端口。仅启动服务时可加 `--no-browser`。

如果老师提供了 Mid Test 格式的角色说明，在终端运行 `./start-ui --scenario "/路径/01_role_initialization.md"`。
它会读取各角色的名称、ID 和职责，映射到现有的执行角色。确认网页里的角色名单后，
再在群聊发送 Task 1。同场景的后续任务在同一会话发送。
默认关闭网页检索，研究角色处理已提供的资料。
复跑需要自行查证近期报道的期中新闻场景时，在启动命令中加 `--allow-search`，优先用 DeepSeek Search 检索。
任务台右上角会显示网页检索状态。更换检索配置需重新启动任务台。
也可用 `--search-provider` 独立选择检索服务。

`mas chat` 进入交互模式，人类和四个 agent 在同一个会话里：

| 输入 | 路由 | 说明 |
|---|---|---|
| `@filer 列出 notes 目录` | 私聊 | 直接调用该 agent，只使用它自己的对话记忆和沙箱 |
| `@searcher @filer 自我介绍` | 多个私聊 | 分别发给每个被 @ 的 agent |
| `查资料并整理成 md` | 群聊 | 交给 Planner（Workforce）拆解，分派给各 agent，回复里列出每个子任务由谁完成 |
| `/agents`、`/history [n]`、`/help`、`/quit` | 命令 | 查看 agent、最近记录、帮助、退出 |

- 群聊会带上最近 6 条群聊记录作为上下文；私聊内容不会进入群聊上下文，其他 agent 看不到。
- 所有消息写入 `data/runs/<run_id>/chat.jsonl`，`channel` 为 `group` 或 `private:<agent>`，带 `task_id`、`success`、`duration_s`，群聊还记录子任务分配。
- 危险操作仍会弹出人工审批；单条消息出错只返回错误，不会退出会话。

## 自定义群聊角色

复制 `configs/agents.yaml`，按团队需要更换角色 ID。给每个自定义 ID 填写 `kind`，选项为 `planner`、`searcher`、`coder` 或 `filer`。团队包含一个协调角色和至少一个执行角色。`role` 是显示名称，`description` 描述能力，`prompt` 定义分工。给协调角色配置 `prompt` 后，群聊可询问关键缺失信息，并用同一个任务 ID 接收下一条群聊回复。

```bash
MAS_DATA_DIR=data/editorial mas chat --team configs/editorial.yaml
```

在 `sandbox` 中设置 `retrieval_provider: deepseek` 可使用 DeepSeek 网页检索，复用 `.env` 中的 `DEEPSEEK_API_KEY`。该请求由宿主程序向 DeepSeek 发出。未配置该选项时使用原有容器检索。代码角色可通过 `required_tools` 指定验收工具，默认要求实际通过 `run_tests`。文稿角色可配置 `required_tools: []` 及 `artifact_formats: [.md, .txt, .html]`，由系统核验实际生成的文件。代码交接会把通过验证的文件副本传给后续代码角色，各角色继续使用自己的工作区。

负责实现功能的代码角色可设置 `require_code_changes: true`，同时验收本轮源码和测试文件的变更。验收或发布角色可以直接复测交接的产物。

## 执行后端

运行任务前，启动 Docker Linux 引擎并构建镜像：

```bash
docker build -t maie5221-mas-sandbox:latest src/mas/sandbox
docker build -t maie5221-agent2-sandbox:latest -f agent2_day1_day2/Dockerfile .
mas run "任务描述" --backend docker
mas eval eval_tasks/sample_tasks.jsonl --backend docker
mas coder "任务描述" --backend docker
```

`run`、`eval`、`coder` 默认均为 `docker`。每个需要执行环境的 agent 使用独立容器，
只挂载自己的工作区；网络、内存、CPU 和进程数量按策略限制。Docker 或镜像不可用时停止，
不会自动切换到宿主机。命令超时会销毁容器及其中的后台进程；CLI 退出时清理运行环境。
模型 API 调用由宿主程序负责，容器的 `network=false` 限制的是其内部命令的网络访问。

显式使用 `--backend local` 只适合可信代码调试。该模式仅设置工作目录，不能限制
绝对路径访问、网络或资源，不能用作正式运行生成代码的沙箱。

Docker Desktop 的用户 socket 可自动识别；也可以通过 `DOCKER_HOST` 显式指定引擎。
离线测试与真实容器测试分别运行：

```bash
python -m pytest -q
MAS_DOCKER_TESTS=1 python -m pytest -q tests/test_docker_integration.py tests/test_coder_docker.py
```

第二条命令需要已启动引擎和已构建镜像，但不需要模型 API key。

## 目录结构

```
configs/agents.yaml        每个 agent 的角色、是否联网、可注入的密钥
agent2_day1_day2/          Agent 2 独立检索包（schema、provider、worker 与配套测试）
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
- [公共结果验收、记忆进化与对话恢复](docs/MEMORY.md)
- [Agent 4（Filer）](docs/AGENT4.md)

公共 agent 已接入真实工具状态记录、未验证结果区分、独立反思会话、经验操作校验和原子维护，
并支持新实例恢复对话。Planner 的最终协调/规划对象也使用公共记忆钩子。
运行 `python scripts/smoke_memory.py` 可在无 API key 的情况下重现失败经验被新实例使用的链路；
该演示使用固定离线模型，不代表真实模型的学习收益。
