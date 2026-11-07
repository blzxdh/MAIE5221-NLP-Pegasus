# Day 5–6 完成情况

实现日期：2026-11-07。Day 5、Day 6 是原十天计划的阶段名称，不表示本次工作发生在两个自然日。

## Day 5：模型查询与证据总结

- 新增 `ResearchAgent`，将查询生成、正文检索和多页面总结串起来。
- 保留 v1.0 搜索和 v1.1 正文接口，新增 v1.2 研究请求/响应 Schema。
- 来源 ID 和 URL 由代码产生，摘要必须引用已有来源；不接受无引用或虚构来源 ID。
- 限制模型调用次数、输入输出长度、来源数量及每页正文长度。
- 默认只使用 DeepSeek/HKGAI；缺少模型配置时返回明确错误，不替换成 mock。
- 新增 `--research` 和 Python 研究入口。

## Day 6：Agent1 委派与 CAMEL

- 新增 `dispatch_search_task(task, searcher)`，接收 `web_search`、`search`、`research`、`find` 类型任务。
- `SearcherAgent` 提供 `run` / `execute_task`，并适配 CAMEL 的 `step` / `astep` / `clone`。
- 使用真实 CAMEL `TaskResult` 表达完成/失败，结果同时含有结构化证据。
- SearchTools 接入已实现的搜索与网页读取，保留原工具签名，检查 runtime 联网权限。
- 每次执行记录独立 searcher runtime 下的 episode，按实际证据结果记录成功或失败。
- 新增 `scripts/run_searcher.py` 和委派任务示例；根目录安装与测试配置覆盖两个包。

## 验证范围

本次运行 `python -m pytest -q -rs`，结果为 **228 passed、3 skipped，197 个 subtests 通过**，耗时 19.37 秒。跳过的 3 项是需显式开启的真实 Docker 测试：2 项 coder 测试、1 项 Docker 集成测试。完整输出见 [测试日志](../evidence/day5_day6_tests.txt)。

wheel 构建通过，已核对包含 `agent2/research.py`、`agent2/research_model.py`、`mas/agents/searcher.py` 和 `mas/orchestration/search_handoff.py`。无密钥时，研究 CLI 返回 `MODEL_CONFIG_ERROR`，委派脚本返回 `SEARCHER_SETUP_ERROR`；两者均以退出码 1 结束，没有伪造研究结果。[验证记录](../evidence/day5_day6_verification.json) 保存了依赖版本、测试结果、打包检查和这两次实际调用响应。

离线测试覆盖查询/总结格式、来源及引用约束、失败状态、网络策略、委派、clone 和 episode。CAMEL 接口测试直接使用已安装的 0.2.90 `SingleAgentWorker`，包括两种结构化输出处理路径；模型和网页内容使用固定测试响应。

当前未配置 DeepSeek/HKGAI 密钥，尚未完成真实模型调用。此前正文读取出现 DNS 失败，历史记录见 [Day 3–4 联网尝试](../evidence/day3_day4_live_attempt.json)。因此，离线测试不能作为真实模型、真实页面或完整 Planner/Workforce 联网成功的证据。

本次仅同步了上游 `main` 的 `9e27247` 中一项已有测试修复：用 `run_argv` 执行参数列表，避免 Windows 风格命令拼接在 POSIX 下失败。该提交的完整 Docker/runtime/CLI 更新尚未合入当前功能分支。

## 仍待后续完成

- 真实 DeepSeek/HKGAI、网页读取和完整 Workforce 联调。
- 摘要质量与引用支持程度的人工/任务集评估。
- 检索在独立容器中的执行与严格总任务时限。
- 完整 memory/evolution、失败恢复策略和最终课程评测。

本次网页读取仍在宿主进程完成；episode 记录不代表完整记忆演化已完成。代码继续交付到 `agent2-web-search` 和草稿 [PR #4](https://github.com/blzxdh/MAIE5221-NLP-Pegasus/pull/4)。
