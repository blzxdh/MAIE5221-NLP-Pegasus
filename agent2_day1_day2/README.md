# Agent2：Day 1–6 搜索、网页读取与证据总结

这是 MAIE5221 NLP Pegasus 的 Agent2 模块。现有流程为：生成查询 → 搜索 → 读取正文 → 去重排序 → 输出带来源的证据摘要。代码继续放在 `agent2_day1_day2/`，保留原来的搜索和正文读取接口；分支为 `agent2-web-search`，对应草稿 [PR #4](https://github.com/blzxdh/MAIE5221-NLP-Pegasus/pull/4)。

Day 5 增加模型生成查询和多页面总结，Day 6 增加 Agent1 的结构化委派入口及 CAMEL worker 适配。当前已做离线接口测试；真实模型、真实网页和完整 Planner/Workforce 联网流程尚未验收。

## 安装

需要 Python 3.10–3.14。在**仓库根目录**运行：

```bash
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# macOS / Linux: source .venv/bin/activate
python -m pip install -e ".[dev]"
```

安装后可以同时导入 `mas` 和 `agent2`，不需要复制模块或手动改 `PYTHONPATH`。只使用 Day 1–4 的独立搜索/网页读取功能时，仍可在本目录安装 `requirements.txt`；研究模式需要仓库根目录的完整安装。

## 配置模型

研究模式只使用 DeepSeek 或 HKGAI，不使用 OpenAI/Anthropic 模型。将密钥配置在自己的环境中，不要提交到仓库或写进任务 JSON。

| 配置 | 环境变量 |
|---|---|
| DeepSeek（默认） | `DEEPSEEK_API_KEY`；可选 `DEEPSEEK_MODEL` |
| HKGAI | `MAS_LLM_PROVIDER=hkgai`、`HKGAI_API_KEY`、`HKGAI_MODEL`、`HKGAI_BASE_URL` |

`python -m agent2 --research` 读取当前进程的环境变量。团队脚本 `scripts/run_searcher.py` 还会通过 `load_dotenv()` 读取本地 `.env`。缺少凭证时返回明确错误，不会换成假数据。

## 使用

以下命令在仓库根目录运行。

只搜索标题、链接和摘要（v1.0，不调用 LLM）：

```bash
python -m agent2 --query "multi agent memory research" --top-k 3
```

搜索并读取正文、去重和排序（v1.1，不调用 LLM）：

```bash
python -m agent2 --query "multi agent memory research" --top-k 3 --read-pages
python -m agent2 --url "https://docs.python.org/3/tutorial/" --max-chars 4000
```

生成查询并总结网页证据（v1.2，需要模型凭证）：

```bash
python -m agent2 --query "What are common approaches to persistent agent memory?" --top-k 3 --research
```

通过 Agent1 委派接口运行（v1.2）：

```bash
python scripts/run_searcher.py --task agent2_day1_day2/examples/research_task.json
python scripts/run_searcher.py --query "Find sources on persistent agent memory" --top-k 3
```

固定搜索示例，不访问网络：

```bash
python -m agent2 --demo --query "multi agent memory" --top-k 2
```

`--demo` 会标记 `metadata.is_mock=true`，不能与正文读取或研究模式组合，也不能作为真实检索证据。`--task` 模式使用 JSON 中的任务字段；`--top-k` 和 `--task-id` 只作用于 `--query`。

## Python 调用

```python
from agent2 import ResearchAgent

result = ResearchAgent().run({
    "task_id": "research_001",
    "query": "What are common approaches to persistent agent memory?",
    "context": "Compare approaches for our course project.",
    "top_k": 3,
})

sources = {item["source_id"]: item for item in result["sources"]}
for finding in result["evidence_summary"]:
    print(finding["statement"])
    for source_id in finding["citations"]:
        print(source_id, sources[source_id]["final_url"])
```

`WebSearchAgent` / `web_search` 的 v1.0 和 `RetrievalAgent` / `retrieve_pages` 的 v1.1 仍可单独调用。研究入口最多使用 5 个来源，每个来源最多 4000 字符；每条结论必须引用现有来源 ID。引用检查只防止无效来源编号，不代表模型结论已被独立核实。

完整请求、返回结构及错误说明见 [接口说明](docs/INTERFACE.md)，团队调用方式见 [接入说明](docs/INTEGRATION.md)。

## 测试和限制

在仓库根目录运行：

```bash
python -m pytest -q
```

本次完整测试结果：**228 passed、3 skipped，197 个 subtests 通过**，耗时约 19.37 秒。3 个跳过项均为未启用的真实 Docker 测试（2 项 coder、1 项 integration），不是已通过的容器验收。完整输出见 [测试日志](evidence/day5_day6_tests.txt)。wheel 构建通过，已核对包内包含 Agent2 研究模块与 `mas` 委派模块；依赖版本和无密钥 CLI 检查见 [验证记录](evidence/day5_day6_verification.json)。

测试配置会同时收集团队 `tests/` 和 `agent2_day1_day2/tests/`。离线测试使用固定模型/网页响应，覆盖查询生成、引用检查、失败状态、委派、真实 CAMEL `SingleAgentWorker` 接口以及 `step` / `astep` / `clone`。真实网络或模型质量不在这些测试的证明范围内。

本次环境未配置 DeepSeek/HKGAI 密钥，因此未完成真实模型调用。此前真实搜索能返回候选，但正文读取遇到 `DNS_ERROR`；记录仍保存在 [Day 3–4 联网尝试](evidence/day3_day4_live_attempt.json)。

网页读取是宿主进程中的受限 HTTP(S) 请求，不是 Docker 容器内执行。网页内容不可信，不会执行页面中的代码、命令或工具请求。CAMEL 适配会记录真实成功/失败 episode，但完整 memory/evolution 和最终课程评测仍待后续完成。

当前状态见 [Day 5–6 说明](docs/DAY5_DAY6_STATUS.md)。Day 1–2、Day 3–4 的状态文件和验证记录保留为历史快照。Day 5、Day 6 是原计划的阶段名称，本次实现日期为 2026-11-07。
