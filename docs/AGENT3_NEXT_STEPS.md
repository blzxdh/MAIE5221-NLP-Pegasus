# Agent 3 下一步开发计划

基准为 MAIE5221-NLP-Pegasus 的 `main`，本地与远端均为 `faa2a95`。PR #1 合入了 Agent 3 提交 `2417297`。后续工作从 `main` 创建小分支，通过 PR 交付。

## 目录对比

新目录的 64 个 Git 跟踪文件中，62 个与旧目录内容一致（忽略换行差异）。其余两个是 README 和 `.gitignore`。新 README 保留远端项目入口和 Agent 3 说明，新的忽略规则额外覆盖 `.env.*`、`.runtime/` 和更多工具缓存。

旧目录独有的内容包括架构及报告模板、分工设计、starter 审查、旧整合克隆、演示日志和运行数据。保留旧目录作为参考。报告需要演示证据时，引用 `data/coder-demo-20261103` 中的结果，运行环境在新目录重新创建。

## Actions 和测试基线

合并记录位于 PR #1 和 `main` 的 Git 历史。合并提交中没有工作流配置，因此该次合并没有生成 Actions 运行。新工作流可以用面向 `main` 的 `pull_request` 和 `push` 触发，分别覆盖合并前后的检查。[GitHub 工作流事件](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows)

第一份 PR 建议用 `ci/agent3-tests`。在 Linux runner 安装项目依赖并运行离线 pytest，另建 Docker 作业构建现有镜像并设置 `MAS_DOCKER_TESTS=1` 跑容器测试。使用脚本模型和临时 Git 仓库，验收标准是 PR 和合并后的 `main` 都能看到结果，并且测试无需课程 API 或 GitHub 写入凭据。Linux 上保留符号链接测试。

## Agent 3 开发顺序

| 优先级 | 工作项 | 验收 |
|---|---|---|
| 已完成 | `test_path` 已纳入程序化验收。 | 只跑其他目录的测试不能完成任务。指定测试失败、未收集或测试后代码变化时返回失败。 |
| P0 | 固定验收用例，区分 Agent 生成的测试与评测方提供的测试。选取修复已有代码、编写新模块、Git-only 和缺少输入四类小任务。 | 每类任务有输入、预期状态、可复现命令和验收证据。修复任务保留同一套评测测试，记录修复前后结果。 |
| P1 | 课程 HKGAI 已通过工具调用与单任务实测，接下来跑固定用例并记录基线。 | 记录模型配置、任务通过率、修复轮次、耗时和失败类型。把模型调用问题与 Docker、Git 或验收失败分开。 |
| P1 | 和 Planner 约定用 `CoderTask` 分发代码及 Git-only 任务，用 `CoderTaskResult` 回传证据。约定 `task_id`、`parent_id`、产物路径及哈希，以及 `needs_input` 的接收和续跑方式。 | 跑通 Planner → coder → 请求补充输入 → 再执行 → 返回可校验产物。Git-only 任务按显式目标验收。 |
| P1 | 补任务取消和交接停点。当前异步入口用线程执行同步任务，取消等待不能直接停止线程。 | 取消或进入交接状态后停止接收新工具调用。验证当前执行收尾、工作区锁释放，并记录任务状态。 |
| P2 | 在指定测试仓库验证真实 GitHub 推送，覆盖审批、凭据失败和推送拒绝。 | 批准内容包含目标分支和 SHA，拒绝审批时远端无变化，成功后校验远端分支 SHA，普通代码容器无推送凭据。 |

近期交付以 CI 和可重复的验收用例为主。在已验证的 HKGAI 接入上扩展模型评测。Planner 契约确定后做跨 Agent 联调。Agent 3 的现有入口与运行说明见 [AGENT3.md](AGENT3.md)。
