# Agent2：搜索与证据总结

Agent2 负责将研究问题变成查询，搜索并读取网页，再返回有来源引用的摘要。独立实现位于 `agent2_day1_day2/agent2`，CAMEL 适配位于 `src/mas/agents/searcher.py` 和 `src/mas/tools/search_tools.py`。

## 运行

在仓库根目录安装项目，并在本地环境配置 DeepSeek 或 HKGAI：

```bash
python -m pip install -e ".[dev]"
python scripts/run_searcher.py --task agent2_day1_day2/examples/research_task.json
```

DeepSeek 需要 `DEEPSEEK_API_KEY`；HKGAI 需要 `MAS_LLM_PROVIDER=hkgai`、`HKGAI_API_KEY`、`HKGAI_MODEL` 和 `HKGAI_BASE_URL`。脚本会加载本地 `.env`，密钥不要提交。

不需要 AgentRuntime 时也可以直接运行研究模块：

```bash
python -m agent2 --query "Find approaches to persistent memory for LLM agents" --top-k 3 --research
```

该入口读取进程环境变量。低层的 `--read-pages` 和搜索模式仍可使用，不需要模型密钥。

## Agent1 调用

```python
from mas.orchestration.search_handoff import dispatch_search_task

result = dispatch_search_task({
    "type": "research",
    "task_id": "planner-search-01",
    "query": "Find approaches to persistent memory for LLM agents",
    "top_k": 3,
}, searcher)
```

`searcher` 由 `build_searcher(AgentRuntime("searcher"), model=...)` 创建。`type` 支持 `web_search`、`search`、`research`、`find`；返回 v1.2 字典。`evidence_summary` 每条结论通过 `citations` 引用 `sources` 中的 `source_id`，最终来源链接在 `final_url`。

已有 Workforce 的 `BUILDERS` 注册保持不变。SearcherAgent 的 `step` / `astep` / `clone` 已适配 CAMEL 0.2.90，使用客观证据状态填充 `TaskResult.failed`，不依靠模型自报成功。

## 验证与边界

```bash
python -m pytest -q
```

本次全仓测试为 228 项通过、3 项真实 Docker 测试跳过，另有 197 个 subtests 通过。wheel 构建与必要模块检查通过，见 [测试日志](../agent2_day1_day2/evidence/day5_day6_tests.txt) 和 [验证记录](../agent2_day1_day2/evidence/day5_day6_verification.json)。

根目录会同时收集团队测试和 Agent2 独立测试。离线测试包含真实 `SingleAgentWorker` 接口，但模型/页面为固定响应；真实模型与完整 Workforce 联网验收尚未完成。当前环境没有模型密钥，历史页面读取也存在 DNS 限制。

网页通过宿主进程中的受限 HTTP(S) 请求读取，不执行网页代码，也不使用网页登录态。此实现不等同于容器内检索。runtime 的配置和 policy 都必须允许联网。基本 episode 记录已接入，完整 memory/evolution 仍是后续工作。

详细说明：

- [Agent2 使用说明](../agent2_day1_day2/README.md)
- [请求与响应约定](../agent2_day1_day2/docs/INTERFACE.md)
- [Agent1/CAMEL 接入说明](../agent2_day1_day2/docs/INTEGRATION.md)
- [Day 5–6 状态](../agent2_day1_day2/docs/DAY5_DAY6_STATUS.md)
