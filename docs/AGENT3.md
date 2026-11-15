# Agent 3：独立开发与多 Agent 对接

2026-11-15：本版包含[固定验收、Planner 续跑与取消协议](AGENT3_ACCEPTANCE.md)。Docker 启动后真实集成 5/5、HKGAI 固定验收 4/4 通过，详见[最新实测](evidence/agent3-20261115-docker/README.md)；[初次复核](evidence/agent3-20261115/README.md)与[2026-11-11 基线](evidence/agent3-20261111/README.md)保留历史状态。真实 GitHub 工具推送验收仍待专用测试仓库；本项目开发分支的 Git 推送不属于该工具的验收。

## 本版更新

- 新增修复已有代码、编写模块、Git-only、缺少输入四类固定验收，独立评测测试在 Coder 工作区外运行，记录修复前后测试哈希。
- 新增 `PlannerCoder.dispatch/resume` 显式入口：等待输入后用新子任务续跑，保留已有工作区产物。没有改动 Workforce 自动拆分协议。
- 新增合作式取消和交接停点：阻止后续工具、模型调用与自动反思；异步取消等待当前线程收尾并释放工作区锁。
- `CoderTask.test_path` 参与程序化验收。测试结果记录实际目标。路径规范化后必须与任务指定目标一致，测试证据还必须对应当前工作区内容。
- 新增回归用例。其他目录的测试即使通过也无法完成任务，`./required` 与 `required` 视为同一路径。
- 历史单任务中，课程 HKGAI 已通过工具调用和 Docker 实测：模型生成行数统计函数，指定目录的两项测试通过。兼容接口需要填写课程网关的 API 基路径，当时使用带 `/v1` 的地址。2026-11-11 四类固定验收则全部 API 超时，结果见基线证据。

## 已实现的范围

Agent 3 继续继承现有 CAMEL `MasAgent`，使用公共 `AgentRuntime` 的工作区、Docker、Policy 和 JSON 记忆；没有引入另一套 agent 框架。API key 可以留空，离线测试使用 CAMEL StubModel 或脚本化假模型。真实模型通过统一工厂接入课程 DeepSeek / HKGAI；2026-11-11 固定验收因 API 超时为 0/4，2026-11-15 恢复后为 4/4。两次均为小样本，不代表整体解题能力。

代码 / 配置的读、列、写、Python 运行，JUnit pytest 验收，有限轮数的失败反馈与修复，以及本地 Git init、status、diff、commit、log、remote、公开仓库 clone 和审批后 push 均已有实现。文档输出仅允许 `.md/.txt`；源码允许 `.py`，项目文本配置允许 `.toml/.ini/.cfg/.json/.yaml/.yml` 和 `.gitignore`。

## 参考项目与具体取舍

| 来源 | 使用的模式 | 本项目实现 |
|---|---|---|
| [CAMEL v0.2.90 ChatAgent](https://github.com/camel-ai/camel/blob/v0.2.90/camel/agents/chat_agent.py)、[SingleAgentWorker](https://github.com/camel-ai/camel/blob/v0.2.90/camel/societies/workforce/single_agent_worker.py) | 工具调用、worker 克隆、async step、结构化 TaskResult | 保留 ChatAgent；CoderAgent 重建 clone 的工具及任务状态，向 Workforce 返回客观 `failed`，而非采信模型自报 |
| [mini-swe-agent v1.17.4 DefaultAgent](https://github.com/SWE-agent/mini-swe-agent/blob/v1.17.4/src/minisweagent/agents/default.py) | model → action → observation，有界执行与错误反馈 | 使用 CAMEL 工具调用而非另建 Bash 解析器；外层补验收失败后的有界修复 |
| [AutoGen SelectorGroupChat](https://github.com/microsoft/autogen/blob/main/python/packages/autogen-agentchat/src/autogen_agentchat/teams/_group_chat/_selector_group_chat.py)（2026-11-03 核对） | 按角色选择下一参与者、HandoffMessage、终止条件 | 只借鉴角色交接契约与明确终止状态；不安装 AutoGen、不实现重复群聊调度 |
| [CAMEL GitHubToolkit](https://github.com/camel-ai/camel/blob/v0.2.90/camel/toolkits/github_toolkit.py) | 角色化 Toolkit、结构化工具入口 | 上游主要处理 PR / issue / 远程读取，本地 commit / push 采用 Git CLI 参数数组 |
| [Git bundle](https://git-scm.com/docs/git-bundle)、[凭据协议](https://git-scm.com/docs/gitcredentials) | 可移交的 Git 对象包、临时 askpass | GitHub 推送从封存 bundle 导入全新 bare repo，隔离源仓库 hooks / 配置与凭据 |

以上为接口复用及设计参考；没有复制 / 引入这些项目的完整系统。测试中的脚本模型仅验证工程链路，不代表真实模型已能独立解决任务。

## 独立运行

在仓库根目录把 `.env.example` 复制为 `.env` 后填写课程提供的配置。已有 `.env` 时直接编辑。

- DeepSeek 使用 `MAS_LLM_PROVIDER=deepseek`、`DEEPSEEK_API_KEY` 和 `DEEPSEEK_MODEL`。
- HKGAI 使用 `MAS_LLM_PROVIDER=hkgai`、`HKGAI_API_KEY`、`HKGAI_BASE_URL` 和 `HKGAI_MODEL`。地址和模型名使用课程提供的值。

填好后先运行 `./.venv/Scripts/python.exe -X utf8 scripts/smoke_deepseek.py`，它会按 `MAS_LLM_PROVIDER` 加载模型。看到工具调用和答案 `42` 后，再运行下面的独立 Agent 3 命令。只测试模型和代码时，`GITHUB_TOKEN` 可以留空。

传入 `--test-path` 可指定工作区内的测试目录或文件。任务要求 `run_tests` 时，框架核对工具实际运行的规范化路径。

先按 [AGENT3_SANDBOX.md](AGENT3_SANDBOX.md) 启动 Docker Linux 引擎、构建沙箱镜像并安装项目依赖。

```powershell
# 无 API 演示：真实 CAMEL 调用工具、Docker 内测试失败 → 修改 → 测试通过 → 本地提交。
# 使用新的数据目录，方便检查生成代码与 Git 历史；不推送 GitHub。
./.venv/Scripts/python.exe -X utf8 scripts/smoke_coder.py --data-dir data/coder-demo

# 后续填入老师的 API 后，运行真实 Agent 3，不启动其他 agent。
./.venv/Scripts/python.exe -X utf8 -m mas.main coder "编写行数统计函数和 pytest 测试" --require run_tests

# Git-only 任务显式指定验收，避免要求无关的 pytest。
./.venv/Scripts/python.exe -X utf8 -m mas.main coder "初始化工作区 Git 仓库" --require git_init
```

CLI 使用现有 `.env` 模型工厂；不提供真实 API 时不要把 stub 的固定文字当作任务成功。演示目录中创建的是 agent 任务仓库，不能替代课程要求的每位组员在项目仓库中的持续贡献。

## 组员如何开始

用现有 MAIE5221-NLP-Pegasus 克隆，在仓库根目录运行。本地已有分支时执行 `git switch codex/agent3-acceptance-lifecycle`。本次按要求仅本地提交，尚未推送；分支后续发布后，其他组员再执行 `git fetch origin` 和 `git switch --track origin/codex/agent3-acceptance-lifecycle`。计划通过 PR 合入 `main`。

启动 Docker 的 Linux 容器引擎后，可以用下面的命令验证代码、工具调用、pytest 和本地 Git 提交。这个演示使用脚本模型，组员可以在各自机器上复现。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e '.[dev]'
docker build -t maie5221-mas-sandbox:latest src/mas/sandbox
.\.venv\Scripts\python.exe -X utf8 scripts/smoke_coder.py --data-dir data/coder-team-demo
```

重复演示时换一个新的 `--data-dir`。真实模型测试按上节填写本机 `.env`。通过团队约定的凭据渠道获取 key，只在各自本机填写，避免放进任务、输入文件、PR 或运行日志。开发 Coder 时优先改 `src/mas/agents/coder*.py`、`src/mas/tools/code_tools.py`、`src/mas/tools/coder_support.py` 和对应测试。接口变动同步到本文。

## Planner / 其他 Agent 的最小契约

```python
from dotenv import load_dotenv
from mas.core import AgentRuntime
from mas.agents.coder import build_coder
from mas.agents.coder_models import CoderTask
from mas.orchestration.hitl import console_approval

load_dotenv(".env")  # 从项目根目录运行此示例

with AgentRuntime("coder", approval_fn=console_approval) as runtime:
    coder = build_coder(runtime)  # 模型来自统一 create_model()
    result = coder.execute_task(CoderTask(
        task_id="code-001", parent_id="goal-001",
        description="根据提供的函数接口实现行数统计，并编写测试。",
        required_tools=("run_tests",), test_path="tests",
        inputs={"README.md": "# 接口\ncount_lines(path) -> int\n"},
        context=["Searcher 提供的文本文档摘要与来源链接放在这里。"],
    ), max_rounds=3)
    print(result.to_dict())
```

`CoderTask` 包含 task_id、parent_id、description、required_tools、test_path、输入文件文本和上下文。`inputs` 经路径 / 格式 / 大小检查，复制进入 coder 自己的工作区，不共享挂载其他 agent 的目录。验收操作由调用方指定，默认 `run_tests`；可组合 `run_tests + git_commit + git_push`。

`CoderTaskResult` 返回 success、status、error、summary、rounds、duration_s、tests、git、artifacts、handoff。产物用 `{agent_id, task_id, path, sha256, size}` 描述，路径是相对于 coder 工作区的路径；接收方应由调度器受控复制，而不是直接读取 coder 的绝对路径。测试报告的 `.mas/...xml` 是内部机器产物，不是对用户生成的文档。

状态含义：

- `completed`：所有要求的工具验收通过，代码 / Git 证据未过期。
- `needs_input`：有结构化交接请求，等待外部输入；不计为完成。
- `budget_exhausted`：达到工具、测试或修复轮数上限。
- `cancelled`：收到合作式取消或 worker stop_event；不计为完成，当前操作收尾后拒绝新调用。
- `failed`：模型、环境、输入或其他执行异常。

模型可调用 `request_handoff(target, reason, needed_input)`，target 为 planner/searcher/filer/human。该工具只返回请求；调用方读取请求并补充资料后可用 `PlannerCoder.resume` 续跑，不自动调用其他 agent 或发送消息。

现有 `build_coder(rt, model)`、`step/astep/clone` 保留。普通 `step/astep` 默认按代码任务要求 `run_tests`，返回 CAMEL `ChatAgentResponse`，其文本和 parsed 都包含客观 `TaskResult(content, failed)`。Git-only 或多验收目标请使用 `execute_task/aexecute_task`。Planner 模块仅重导出 `PlannerCoder`，现有自动调度行为保持原样；显式续跑示例见[接口说明](AGENT3_ACCEPTANCE.md#planner-显式接口)。

### 协作时如何传递任务和产物

| 角色 | 对接方式 |
|---|---|
| Planner | 生成唯一的 `task_id` 并带上 `parent_id`。同步入口用 `execute_task`，异步入口用 `aexecute_task`。明确 `required_tools` 和 `test_path`。仅提交的任务可用 `required_tools=("git_commit",)`。 |
| Searcher | 把带来源链接的短摘要交给 Planner，放进 `context`。可直接用的短文本按相对路径放进 `inputs`，例如 `inputs={"spec.md": "..."}`。 |
| Filer | 由调用方读取 `artifacts` 清单。将相对路径解析到生产方工作区，校验 SHA-256 后，再复制到接收方工作区。 |
| 任务发起人 | 遇到 `needs_input` 时查看 `handoff.target`、`reason` 和 `needed_input`。使用同一 `PlannerCoder` 实例的 `resume(task_id, inputs=...)` 补齐资料，以新 task_id 和指向上一轮的 parent_id 续跑。 |

单机可通过 `AgentRuntime("coder", data_root=...)` 为独立演示或不同任务批次指定数据根。调用方负责选择任务工作区并收集产物。工作区根可从 `runtime.workspace.root` 取得，`artifacts[].path` 和 `tests.report` 均相对于该根。输出结果的 `success` 用于判定是否完成，`summary` 供人阅读。桥接器状态仅保存在内存中，适合同一调用方串行使用；自动交接路由、持久化恢复和跨 Agent 文件复制仍由调用方接入。

## 成功判定与修复边界

- 默认最多 3 个反馈轮次，每轮 CAMEL 最多 8 次模型迭代，每任务最多 40 次工具调用、4 次测试运行；构造 CoderAgent 或 execute_task 时可调整。
- `run_tests` 解析 JUnit testcase，而非正则匹配模型 / shell 的“passed”文字。退出码非零、错误、未收集测试、全部跳过、超时、无有效报告都不会通过。
- 验证记录包含工作区内容快照。测试期间修改文件、测试后通过工具或 shell 再修改代码，均需要重新验证。运行时使用独立且禁写的 Python bytecode 缓存位置，避免同秒同长度修改误用旧 pyc。
- Git 证据也绑定工作区快照；同时要求 commit 与 push 时，两者 SHA 必须相同。提交后再修改文件不能继续宣称“所有代码已提交”。推送 bundle 最大 64MB，超限明确失败。
- `.git/.mas`、虚拟环境、pytest / Python 缓存不进入内容快照。快照限单文件 8MB、总计 32MB、2000 文件，超限明确失败，适用于本课程的小型代码任务。
- 模型和工具输出均不足以验证任意自然语言业务需求；高层调用方仍须提供正确的测试与验收条件。框架不证明模型生成的测试本身充分。

## Git 流程与凭据

1. `git_init` 初始化独立仓库并加入内部日志、缓存和密钥文件忽略规则；`git_clone` 只支持公开 GitHub HTTPS 仓库，私有 clone 认证暂不实现。
2. `git_commit` 使用参数数组、默认 agent 专用身份 `MAS Coder <mas-coder@localhost>`。可用 `MAS_GIT_AUTHOR_NAME/EMAIL` 覆盖，只作用于该命令。检查暂存区内的密钥文件和当前环境凭据，不修改全局 Git 身份；该检查不是全历史密钥扫描。
3. `git_remote(url, remote, repo)` 只接受无凭据的 GitHub HTTPS URL，或工作区内的本地 remote。Git 命令关闭 hooks / credential.helper / fsmonitor；Windows 挂载目录仅通过命令配置显式信任当前校验仓库，不使用 `safe.directory=*`。
4. `git_push` 固定本地分支的 SHA 和目标 ref。GitHub 路径先创建 bundle，再复制到工作区外的临时封存目录。审批展示实际 URL、SHA、目标分支和 bundle hash；拒绝则不启动凭据容器。
5. 仅批准后，独立短生命周期容器以只读方式挂载该 bundle。在新建 bare repo 中导入对象并核对 SHA，使用静态 askpass 脚本读取环境中的 `GITHUB_TOKEN`。源仓库配置、hooks、工作树代码不会进入凭据容器。Token 不作为模型参数，不写入项目文件、Git config 或日志；容器结束后删除。
6. 不提供 force push。认证、网络、权限、拒绝更新等错误以结构化失败反馈。真实 GitHub 写入需要有效 Token 与审批；当前尚未进行外部 GitHub 推送验证。

用于测试的本地 bare remote 可放在 `.mas/remote.git`；该路径不会污染工作区验证快照。普通代码容器始终不携带 GitHub / LLM 凭据。Docker 管理端属于可信主机边界。

## 记忆、并发与当前限制

工具真实成败写入公共 episodes.jsonl；任务级结果写入 `data/memory/coder/coder_tasks.jsonl`，包含父子 task_id、耗时、测试和产物。没有替代组员负责的反思 / 进化模块。

每个 clone 有独立 CoderSession、工具、预算和测试状态。同一工作区的任务串行，避免并行 clone 的写文件 / Git 操作互相覆盖；不同 agent 的工作区仍可并行。async 接口将整个同步工作放到线程中，不阻塞其他 agent 的事件循环。取消 `aexecute_task/astep` 会设置该调用独有的停止事件，等待当前操作与线程收尾、释放工作区锁后再抛出 `CancelledError`；不会强杀同步模型请求，等待时间受当前模型 / 执行器超时约束。同步入口可用 `cancel_task()`，worker stop_event 同样生效。交接与取消均阻止后续工具、模型调用和自动反思。

全体 agent 的自动交接路由、产物复制服务和跨成员在线联调仍不属于本次已完成范围；真实模型当前仅完成四类小任务的单次固定验收。

Agent 3 当前要求非流式模型，确保输出之前已完成工具验收；clone 保留 Workforce 的 pause/stop 控制对象，同时重建自己的任务状态与工具。

## 验证命令

```powershell
# 离线：假模型 + 真实本地 Python/pytest/Git，临时 bare remote，无网络。
./.venv/Scripts/python.exe -X utf8 -m pytest -q tests/test_coder_tools.py tests/test_coder_agent.py tests/test_git_transport.py tests/test_coder_acceptance.py tests/test_coder_lifecycle.py tests/test_coder_planner.py

# 显式开启真实 Docker：完整工具闭环、独立 bundle 传输；不访问外部 GitHub。
$env:MAS_DOCKER_TESTS = '1'
./.venv/Scripts/python.exe -X utf8 -m pytest -q tests/test_coder_docker.py tests/test_docker_integration.py
Remove-Item Env:MAS_DOCKER_TESTS
```

## 历史验证结果（2026-11-03）

以下保留当时结果；本次状态以 [2026-11-15 最新实测](evidence/agent3-20261115-docker/README.md)为准。

- 全量回归：86 passed、1 failed、3 skipped。唯一失败为原有 Windows 符号链接创建权限测试（WinError 1314），尚未执行到越界断言；未改变系统权限或关闭该测试。
- 收尾修改后的 Agent 3 专项回归：36 passed，覆盖 JUnit 各种结果、过期证据、预算、真实本地 Git / bare remote、凭据脱敏、修复循环、交接、CAMEL 实际工具调用、worker clone 和同工作区串行。
- 真实 Docker 集成：3 passed，覆盖原沙箱隔离、实际写测改提交，以及只读 bundle 凭据容器向容器内临时 bare 仓库的推送。不访问外部 GitHub。
- 无 API 演示已保存到 `data/coder-demo-20261103/`：先测试失败，再修复、测试通过并创建本地提交 `36118ebc33f50d63f7e1f33fea8cb488ee4c715a`，任务耗时 7.203 秒。结果和日志可直接检查；模型是脚本化 StubModel，不代表真实 LLM 能力测试。
- 没有填写 API key，没有调用真实 DeepSeek / HKGAI，也没有向 GitHub 推送。专用凭据通道的外部认证 / 权限 / 网络行为待有效 Token 与明确推送任务后验证。
