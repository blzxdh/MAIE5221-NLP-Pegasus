# Agent2：issue #10 修复与期中联测

对应 [Agent2 改进事项 #10](https://github.com/blzxdh/MAIE5221-NLP-Pegasus/issues/10) 和 [共同事项 #14](https://github.com/blzxdh/MAIE5221-NLP-Pegasus/issues/14)。

老师的 `Mid_Test.zip` 是三组场景、每组连续两个任务的人工测试输入，不是 `pytest` 测试包。Agent2 负责检索与证据交接；预约系统、文章、投资方案和 HTML 幻灯片属于整组协作产物。本页的 smoke 只验证 Searcher 与群聊的连接，不代表老师六个任务已经完成。

## 群聊反馈修复（2026-11-17）

组内反馈提到 503/904 字符查询被拒绝，以及模型超时后摘要格式验证失败。复现发现：Searcher 把完整任务直接作为最多 500 字符的搜索查询验证，在模型压缩查询前就返回了 `INVALID_REQUEST`；SDK 的超时类型也未被准确分类。

本次更新原 PR #17，并按组内要求提交正式待审 PR：

- Searcher 接收长任务时，用不超过 500 字符的开头作为查询锚点，把完整任务放入 context，两个模型阶段均可读到末尾限制条件。已有 context、父任务与前置任务内容继续保留；合并内容超过 10000 字符明确拒绝，不静默截断。直接搜索接口及模型生成的搜索查询仍受 500 字符限制。
- 查询阶段最多尝试 2 次，摘要阶段最多 3 次，正常仍为 2 次调用，总上限 5 次。仅恢复超时、连接失败或无效响应；摘要恢复复用已有来源，不重复检索。持续失败仍返回错误，不把部分网页失败包装成完整成功。
- SDK 超时和连接失败分别返回 `MODEL_TIMEOUT`、`MODEL_CONNECTION_ERROR`。完整 JSON 代码块兼容 CRLF 与大小写；未知、缺失或重复引用仍被拒绝。修复提示不重放失败输出或异常原文。
- 两份响应 schema、Searcher 校验和联测报告统一记录真实调用次数。新增同群连续长任务的集成回归，覆盖超时、非法引用、恢复完成与下一任务上下文。

Linux 全量回归命令及结果：

```bash
PYTHONPATH=src:agent2_day1_day2 python -m pytest -q -rs tests agent2_day1_day2/tests
# 671 passed, 6 skipped, 286 subtests passed in 51.91s
```

6 个跳过项仍为真实 Docker opt-in 测试。定向回归使用固定模型响应/内存传输，不代表真实模型输出质量；本环境没有真实模型凭据或 Docker CLI/socket，老师完整场景与 macOS 原机仍需组内复验。5 次是模型调用次数上限，不是整项任务的总墙钟截止时间。

## 前一轮修复与验证结果（2026-11-15）

本轮从主分支 `64af389` 开始，针对 issue #10 完成以下改动：

| 问题 | 改动与验收范围 |
|---|---|
| 搜索后端不可用 | 默认在总时间预算内依次尝试 DuckDuckGo、Brave、Yahoo、Startpage；显式指定单后端时不切换。保留最终后端与每次尝试的状态、错误代码和耗时；所有后端失败仍返回错误。 |
| 重试时事件循环已关闭 | 每次模型调用在当前事件循环内创建、关闭自己的客户端；显式传入的真实模型后端也按配置创建独立客户端，调用者的原客户端不被关闭。回归覆盖连续调用和失败后的再次调用。 |
| 检索错误缺少细节 | 保留长度受限且脱敏后的原始错误信息；后端诊断可穿过容器、ResearchAgent 和团队 Searcher 的校验边界。 |
| macOS 并发历史锁创建 | 用 `O_CREAT \| O_EXCL` 创建锁，已存在时仅打开；保留文件描述符与链接安全检查。Linux 上覆盖并发和模拟该系统错误，macOS 原机仍待复验。 |
| HKGAI 兼容 | 分开选择模型和搜索服务。本地入口的 `auto` 在 HKGAI 模型下选 DDGS；显式选 DeepSeek 搜索仍需要独立的 `DEEPSEEK_API_KEY`，不会把 HKGAI 密钥发给 DeepSeek。 |
| 团队联测与指标 | 补充私聊任务 ID、群聊上下文、真实 CAMEL worker 路由和失败传播的离线集成回归，并提供真实联测和指标统计脚本。 |

全量 `pytest` 在 Linux 开发环境、`PYTHONPATH=src:agent2_day1_day2` 下运行，同时收集团队 `tests/` 与 `agent2_day1_day2/tests/`：

| 源码状态 | 测试结果 | 子测试 | 耗时 |
|---|---|---|---|
| 主分支基线 `64af389` | 550 passed，6 skipped | 287 subtests passed | — |
| 本轮最终修复 | **614 passed，6 skipped** | **286 subtests passed** | **31.26 秒** |

6 个跳过项都是未启用的真实 Docker opt-in 测试，不能算容器验收通过。本轮没有真实模型凭据或 Docker CLI/socket，预检查如实返回 `blocked / MISSING_MODEL_CONFIGURATION`，没有发起模型调用。真实 Docker + HKGAI/DeepSeek + Planner 联测及 macOS 原机验证仍待执行；上述离线数字不代表老师三个场景、六个任务已经完成。

复现本轮完整离线命令：

```bash
PYTHONPATH=src:agent2_day1_day2 python -m pytest -q -rs
```

## 先跑离线回归

在仓库根目录的 PowerShell 执行：

```powershell
.\.venv\Scripts\python.exe -m pytest -q -rs
```

`tests/test_searcher_midterm.py` 使用真实 `ChatRouter`、已注册的 `TaskAwareWorker`、Searcher 和 ResearchAgent，替换模型、网页结果与 Planner 拆解选择为固定数据。它检查：

- 私聊日志和 Searcher episode 使用同一任务 ID；连续私聊与下一次独立调用不串 ID。
- 同一群聊第二个任务收到前一个任务的问题和结果；私聊内容不进入群聊上下文。
- CAMEL worker 的池化及非池化路径保留父子任务 ID；检索失败传播为 `FAILED`，而不是完成。
- 报告统计任务、子任务的完成率及执行时间，不把人类提示或 Planner 的格式校验当成任务成功。

这些用例不证明真实网络可达、模型生成质量、真实 Docker 隔离或 macOS 平台已通过。

## 配置模型和真实检索

团队入口仍采用 **宿主机模型调用 + Docker 内 DDGS 检索和网页读取**。模型可以是 DeepSeek 或 HKGAI；容器不注入模型密钥。`.env` 仅在本地保存，不提交。

HKGAI 按课程提供的值设置：

```dotenv
MAS_LLM_PROVIDER=hkgai
HKGAI_API_KEY=填入自己的密钥
HKGAI_MODEL=课程提供的模型名
HKGAI_BASE_URL=课程提供的接口地址
```

DeepSeek 则设置 `MAS_LLM_PROVIDER=deepseek` 和 `DEEPSEEK_API_KEY`。独立 DeepSeek 搜索脚本的 v1.3 响应与团队 v1.2 路径不同；之前独立脚本的成功结果不能代替本次团队验收。HKGAI 模型凭据也不能拿来调用 DeepSeek 的搜索服务。

启动 Docker Desktop 后，在仓库根目录执行：

```powershell
docker info --format '{{.OSType}}'
docker build -t maie5221-agent2-sandbox:latest -f agent2_day1_day2/Dockerfile .
.\.venv\Scripts\python.exe scripts/verify_agent2_midterm.py --live --mode both --backend docker --report data/agent2_midterm/report.json
```

脚本实际运行一次 Searcher 私聊和同一群聊里的两次检索任务。群聊通过真实 Planner/Workforce 拆解，不能预定它一定成功。它使用新的数据目录，先启动真实检索容器，再调用模型。`--live` 会消耗所配置模型的额度。省略 `--live` 只检查模型配置，不调用模型，也不会报告测试通过。`--backend local` 仅供可信代码调试，不能用它证明 Docker 已通过。

成功须同时满足：

1. 三次对话均完成；两次群聊都有实际分配给 Searcher 的 `DONE` 子任务。
2. 每个已完成的实际任务都有对应的最终 ResearchAgent 结果，`is_mock=false`，有真实来源与带引用的发现，状态为 `success` 或 `partial_success`。恢复前的失败尝试保留在报告中，最终结果按 task_id 关联。部分候选网页失败时，报告通过 `completed_with_warnings` 标记已完成任务中的告警数量。
3. JSON 报告中的 `status` 为 `passed`。`full_teacher_midterm_verified` 始终为 `false`，因为本脚本没有执行老师完整场景。

搜索未取得可读来源且查询阶段还有一次调用预算时，会根据完整任务和原始约束生成更简短的替代查询。最多执行两次检索，总模型调用仍限制为五次，摘要重试复用已取得的来源。之前的搜索错误和两次后端尝试均保留在诊断中，后端尝试窗口最多保留最近十二条。

Workforce 的质量评估使用可读的结论和来源链接，由模型继续检查是否满足任务要求。原始 JSON 供下游任务获取来源正文和诊断信息。

退出码：`0` 为 smoke 通过或已有日志统计完成；`1` 为执行失败；`2` 为配置/运行环境未就绪或未指定 `--live`。所有后端不可用、模型出错或无检索来源都不会被包装成成功。

报告只保留状态、计数、模型调用次数、所选后端、各后端的尝试状态/错误代码/执行时间，不保存提示词、网页正文、密钥或本机绝对路径。完整群聊记录留在本地 `data/agent2_midterm/<run_id>/chat/chat.jsonl`。分享前检查其中的人类输入和模型输出。

## 组长运行老师测试时

1. 每个场景创建新群组，配置老师规定的四个角色。项目当前的 planner/searcher/coder/filer 是能力分工；不能仅改名称就宣称已覆盖所有角色。
2. 在同一个群组先给 Task1，根据实际对话澄清需求，再给 Task2，保留 Task1 的需求、结论和产物。不要把预先编写的问答当成人类互动记录。
3. Agent2 的新闻检索需保留来源日期、原文与相反证据；金融检索需注明截至日期，区分事实与预测。不要把“2026 年末视角”写成已经验证了尚未发生的事件。
4. 保留完整对话与实际产物，按各场景的实际目标验收；引用 ID 合法不等于引用一定支持结论。
5. 汇总日志中的任务指标，并由组长补充产物质量评价：

```powershell
.\.venv\Scripts\python.exe scripts/verify_agent2_midterm.py --from-log data/runs/实际运行编号/chat.jsonl --report data/agent2_midterm/team-metrics.json
```

`task_completion_rate` = 明确完成的任务数 / 已记录的任务回复数，未验证也计入分母；`subtask_completion_rate` = `DONE` 子任务数 / 已记录子任务数。无观测时为 `null`。它们是系统报告的完成率，不是独立评审的质量得分。单独缺少完成回复的中断任务不会出现在该分母中，需要和原始测试任务清单核对。

## 提交记录与验证边界

issue #14 要求保留小步提交历史的截图：在本次 PR 的 **Commits** 页截图，画面保留仓库名、分支和提交列表。截图证明提交记录，不证明模型/网络测试通过；不要把 `.env` 或密钥放进画面。

本次开发环境未配置真实模型密钥，也没有 Docker CLI/socket，因此真实 HKGAI/DeepSeek + Docker + Planner 联测需要在组员具备这些条件的环境运行上述命令。macOS 并发问题须在 macOS 上重跑相关回归；Linux 的通过记录不能代替它。未完成这些实测前，issue 的相应条目保持待验收。
