# Agent 3 开发状态与后续计划

更新于 2026-11-15。开发分支：`codex/agent3-acceptance-lifecycle`，PR 目标：`main`；已执行 `git pull --ff-only origin main`，基准为 `8103e93`。

## 本版交付

| 工作项 | 当前状态与边界 |
|---|---|
| 固定验收 | 修复已有代码、编写新模块、Git-only、缺少输入四类用例。独立评测只导出指定模块到新工作区，测试由评测方注入；修复前后记录相同测试哈希。无代码任务递归检查 Python 文件，排除内部目录。 |
| 模型基线 | 2026-11-15 HKGAI 与脚本模型在真实 Docker 上均为 4/4，修复前后独立测试哈希一致；2026-11-11 API 超时 0/4 作为历史记录保留。当前只是单次小样本。 |
| Planner 显式接口 | `PlannerCoder.dispatch/resume` 使用 CoderTask/CoderTaskResult；等待输入后补充资料，生成新 task_id，parent_id 指向等待任务，保留原工作区与验收目标。状态仅在内存中，调用方应串行使用。 |
| 生命周期 | 合作式取消阻止后续工具、模型调用及自动反思；异步取消等待当前线程收尾与锁释放，再抛 CancelledError。记录 cancelled 状态，覆盖排队取消与后续任务。 |
| Git 工具验证 | 已覆盖本地批准/拒绝、bare remote 成功及 non-fast-forward 拒绝、模拟认证失败反馈；历史 Docker 验证覆盖只读 bundle 通道与普通容器无凭据。真实 GitHub 工具推送仍延期。 |

接口与复现命令见 [Agent 3 说明](AGENT3.md)、[固定验收与接口](AGENT3_ACCEPTANCE.md)。最新结果见 [Docker / HKGAI 实测](evidence/agent3-20261115-docker/README.md)，[初次复核](evidence/agent3-20261115/README.md)与[2026-11-11 基线](evidence/agent3-20261111/README.md)保留原始历史状态。

## 后续工作与验收条件

1. **扩大模型样本与复现实验。** Docker 和课程网关已恢复，四类 HKGAI 固定用例单次 4/4。后续用新输出目录和 `--repeat` 扩大样本，继续保留模型、预算、耗时、轮次、动作及错误分类。
2. **与 Planner 调用方联调。** 在真实调用路径验证 needs_input → 补资料 → 新子任务续跑与产物哈希检查。显式桥接已测，但未改变 CAMEL Workforce 自动拆分协议，未宣称完成跨成员在线联调。
3. **专用 GitHub 测试仓库验收。** 提供测试仓库后，验证拒绝审批时远端不变、无效凭据失败、批准后远端 SHA 一致，以及拒绝更新。开发者通过 Git CLI 推送本项目分支不等于 Coder 工具通过此项验收。
4. **团队维护项。** 已最小修复 socket 测试路径写法和 Filer Windows 并发替换的暂时拒绝；缺少符号链接权限时仅对应测试明确 skip，原安全断言保留。Windows 全量启用 Docker 为 535 passed、8 skipped。后续可按团队约定补 Linux CI 与独立 Docker 作业。

## 修改范围

开发 Coder 优先修改 `src/mas/agents/coder*.py`、`src/mas/tools/code_tools.py`、`src/mas/tools/coder_support.py` 及对应测试。本版新增验收器、评测脚本和 `coder_handoff.py`；公共 Planner 仅增加显式桥接器导出。后续按实际失败补充 Filer 原子替换的有界重试和测试跨平台适配，没有改动 Searcher 业务、公共记忆或群聊路由。

真实 API 凭据仅保存在本机 `.env`；运行数据在被忽略的 `data/`，提交的证据为脱敏报告。不要将历史脚本模型结果作为真实 LLM 能力数据。
