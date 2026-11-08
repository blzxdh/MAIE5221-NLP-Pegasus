# Agent2：搜索、证据总结与检索经验

Agent2 将研究问题变成查询，搜索并读取网页，返回带来源编号的摘要。独立实现位于 `agent2_day1_day2/agent2`，团队入口为 `src/mas/agents/searcher.py`。Day 7–8 增加检索历史、失败恢复和容器 worker；v1.0/v1.1/v1.2 返回结构不变。

## 运行

在仓库根目录安装项目，并构建两个镜像：

```bash
python -m pip install -e ".[dev]"
docker build -t maie5221-mas-sandbox:latest -f src/mas/sandbox/Dockerfile .
docker build -t maie5221-agent2-sandbox:latest -f agent2_day1_day2/Dockerfile .
python scripts/run_searcher.py --task agent2_day1_day2/examples/research_task.json --backend docker
```

DeepSeek 需要 `DEEPSEEK_API_KEY`；HKGAI 需要 `MAS_LLM_PROVIDER=hkgai`、`HKGAI_API_KEY`、`HKGAI_MODEL` 和 `HKGAI_BASE_URL`。脚本加载本地 `.env`，密钥不要提交。模型调用在 host，搜索和网页读取在 searcher 容器；容器不接收模型密钥。Docker 或镜像不可用时返回错误，不自动切换执行环境。

`--backend local` 仅用于显式的可信本地调试，没有容器隔离。`--data-root` 可指定此次 runtime 的数据根目录。详细构建、边界和容器验收方法见 [沙箱说明](AGENT2_SANDBOX.md)。

独立入口仍可使用：

```bash
python -m agent2 --query "Find approaches to persistent memory for LLM agents" --top-k 3 --research
```

这个入口读取进程环境变量，直接在 host 执行，默认不保存历史。低层搜索、`--read-pages` 和 `--url` 不需要模型密钥。

## Agent1 调用

```python
from mas.agents.searcher import build_searcher
from mas.core import AgentRuntime
from mas.orchestration.search_handoff import dispatch_search_task

with AgentRuntime("searcher", backend="docker") as runtime:
    searcher = build_searcher(runtime)
    result = dispatch_search_task({
        "type": "research",
        "task_id": "planner-search-01",
        "query": "Find approaches to persistent memory for LLM agents",
        "top_k": 3,
    }, searcher)
```

`type` 支持 `web_search`、`search`、`research`、`find`，均返回完整 v1.2 研究结果。结论的 `citations` 引用 `sources` 中的 `source_id`，链接在 `final_url`。CAMEL 0.2.90 的 `step` / `astep` / `clone` 和已有 `BUILDERS` 注册保持兼容。

## 记忆与改进

默认 Searcher 把历史写到自己的 `workspace/memory/agent2_history.json`。每条记录保存查询、生成的搜索词、状态、耗时、来源数量，以及域名可读/失败结果；不保存正文或完整 URL 路径、查询参数。该文件与团队已有 episode 记录用途不同。

下次相似查询读取最近的非 mock 历史，只在候选的词面相关性相同时，优先尝试近期成功的域名。失败域名不会永久封禁，历史也不能跳过公网 URL 和 TLS 校验。这是可检查的规则改进，不是模型训练或来源可信度评分。

可复现的离线实验：

```bash
python scripts/evaluate_searcher_memory.py
```

它先记录失败，再用新实例重读 JSON 并改变相同相关性候选的顺序。页面、模型和耗时均为固定模拟数据，历史放在临时目录并在退出时删除；输出不能当作真实搜索收益或性能加速证据。

## 验证与边界

```bash
python -m pytest -q -rs
```

Day 7–8 全仓回归：**341 passed、6 skipped，197 个 subtests 通过**，耗时 19.43 秒。6 个跳过项均为未开启的真实 Docker 测试，不计为容器验收成功。完整记录见 [测试日志](../agent2_day1_day2/evidence/day7_day8_tests.txt)。[离线记忆实验](../agent2_day1_day2/evidence/day7_day8_memory_demo.json) 的 `demonstration_passed=true`，仅证明模拟条件下历史读取与顺序变化按预期工作。

当前环境没有 Docker CLI/socket，也未配置真实模型凭证。离线固定响应测试不能证明真实容器、模型质量或完整 Planner/Workforce 联网任务已通过。历史页面读取还存在 DNS 限制。草稿 PR 在完成这些实测前保持草稿。

详细说明：

- [独立模块使用说明](../agent2_day1_day2/README.md)
- [请求与响应约定](../agent2_day1_day2/docs/INTERFACE.md)
- [Agent1/CAMEL 接入](../agent2_day1_day2/docs/INTEGRATION.md)
- [Day 7–8 状态](../agent2_day1_day2/docs/DAY7_DAY8_STATUS.md)
