# Agent2：Day 1–8 搜索、证据总结与检索经验

这是 MAIE5221 NLP Pegasus 的 Agent2 模块。现有流程为：生成查询 → 搜索 → 读取正文 → 去重排序 → 输出带来源的证据摘要。代码继续放在 `agent2_day1_day2/`，保留原来的搜索和正文读取接口；分支为 `agent2-web-search`，对应草稿 [PR #4](https://github.com/blzxdh/MAIE5221-NLP-Pegasus/pull/4)。

Day 5–6 增加模型查询、证据总结和 Agent1/CAMEL 委派。Day 7–8 增加持久检索历史、同相关性候选的经验排序、有限重试及容器检索 worker。

2026-11-08，用户 Windows 本机的独立 DeepSeek 入口已完成真实联网验证：2 个来源、2 次模型调用、8 条带引用总结，返回 `success`、`is_mock=false` 且无错误。该结果对应本地 v1.3 路径；真实 Docker 和完整 Planner/Workforce 联调仍待验收。详见 [Windows / DeepSeek 验证记录](docs/WINDOWS_DEEPSEEK_VALIDATION.md)。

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

搜索默认固定使用 DuckDuckGo，适配器针对 `ddgs==9.16.1`。未启用或无效的 backend 返回 `INVALID_CONFIG`，不会自动换引擎。HTTP 429 返回 `RATE_LIMITED`，403 返回 `HTTP_FORBIDDEN`，其他非 200 状态（包括 202）返回 `HTTP_ERROR`，这些响应不自动重试。HTTP 200 仍可能因未解析到结果返回 `no_results`，不代表网上没有相关资料；错误输出不包含响应正文、代理地址或凭据。

搜索并读取正文、去重和排序（v1.1，不调用 LLM）：

```bash
python -m agent2 --query "multi agent memory research" --top-k 3 --read-pages
python -m agent2 --url "https://docs.python.org/3/tutorial/" --max-chars 4000
```

生成查询并总结网页证据（v1.2，需要模型凭证）：

```bash
python -m agent2 --query "What are common approaches to persistent agent memory?" --top-k 3 --research
```

通过 Agent1 委派接口运行（v1.2，默认 Docker）：

```bash
docker build -t maie5221-mas-sandbox:latest -f src/mas/sandbox/Dockerfile .
docker build -t maie5221-agent2-sandbox:latest -f agent2_day1_day2/Dockerfile .
python scripts/run_searcher.py --task agent2_day1_day2/examples/research_task.json --backend docker
python scripts/run_searcher.py --query "Find sources on persistent agent memory" --top-k 3 --backend docker
```

容器仅执行搜索和正文读取，LLM 调用留在 host；Docker 失败不自动回退。只有显式 `--backend local` 才使用可信本地调试模式；它没有容器隔离。`--data-root` 指定 runtime 数据根目录。`python -m agent2` 的独立入口仍直接在 host 执行。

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

## Day 7：检索历史

默认团队 Searcher 使用自己工作区中的 `memory/agent2_history.json`。独立 `ResearchAgent()` 默认不持久化；需要时显式传入：

```python
from agent2.history import HistoryStore
from agent2.research import ResearchAgent

history = HistoryStore("data/agent2_private/memory")
result = ResearchAgent(history=history).run({"query": "persistent agent memory", "top_k": 3})
print(history.metrics())
```

历史默认保留 100 条尝试，记录查询、生成词、状态、来源数量、执行时间和域名结果。只保存来源 origin，不保存页面正文、URL 路径和查询参数；可识别的查询凭据会脱敏，但任务中仍不应放密钥。

后续检索使用最近 30 天、最多 20 条相似非 mock 记录，参考每个域名最近 3 次可读性结果，在相同词面相关性的候选之间调整顺序。它不替代相关性排序，不保证事实正确，也不永久屏蔽失败站点。损坏历史保留原文件并返回安全告警，不抹掉已经取得的证据。

离线复现实验在仓库根目录运行：

```bash
python scripts/evaluate_searcher_memory.py
```

实验使用临时历史、新建实例重读 JSON，展示候选顺序变化及部分成功。模型、页面和时间均是固定模拟值，不访问网络；输出标记 `is_fixture=true`、`timing_type=simulated`，不证明真实检索质量或延迟改善。

## Day 8：异常恢复与隔离

`RetrievalAgent` 默认 `page_retries=1`、`total_timeout=60`。重试只针对超时、DNS 错误和 HTTP 500/502/503/504；403/429、证书校验失败、私网地址等不重试。单个坏站点不终止其他候选，已得到正文时可返回 `partial_success`。

host 的总预算是软调度截止时间，不能强制终止系统 DNS。团队 Docker worker 另有执行硬超时，超时清理整个容器，不在 host 重跑。文件空间、镜像构建和真实验收见 [沙箱说明](../docs/AGENT2_SANDBOX.md)。

## 测试和限制

在仓库根目录运行：

```bash
python -m pytest -q -rs
```

同步 `main` 后的最新全仓离线回归：**449 passed、6 skipped，287 个 subtests 通过**，耗时 21.14 秒。验证源码以合并提交 [`599056e`](https://github.com/blzxdh/MAIE5221-NLP-Pegasus/commit/599056eac1be48eeaf90467181942f55eff4f6ab) 为依据，包含最新公共 memory 源码及测试；公共 memory 与 Agent2 的兼容回归通过。6 个跳过项均为未开启的真实 Docker 测试，不计为容器验收成功。该结果来自开发执行环境；最终补丁后的 Windows 全仓回归和同步 `main` 后的 Windows 联网重跑尚未取得输出。验证出处与限制见 [本轮记录](evidence/windows_deepseek_validation.json)。

合并 `main` 前，本轮修复后的离线回归为 **404 passed、6 skipped，287 个 subtests 通过**，耗时 20.89 秒，保留为历史结果。

历史 Day 7–8 全仓回归为 **341 passed、6 skipped，197 个 subtests 通过**，耗时 19.43 秒。测试同时收集团队 `tests/` 和 `agent2_day1_day2/tests/`，覆盖历史持久化与读取、失败恢复、隔离边界及现有 CAMEL 接口。完整输出见 [历史测试日志](evidence/day7_day8_tests.txt)。[离线记忆实验](evidence/day7_day8_memory_demo.json) 的 `demonstration_passed=true`，页面、模型与耗时仍为模拟值。Day 1–8 的阶段记录保留为历史快照。

上述 Day 7–8 历史记录生成时，执行环境没有 Docker CLI/socket 或 DeepSeek/HKGAI 密钥，因此当轮没有完成真实容器与模型验证。此前页面读取的 DNS 问题见 [Day 3–4 联网尝试](evidence/day3_day4_live_attempt.json)。本轮用户本机的独立 DeepSeek 成功记录补充了本地联网验证；离线和 mock 容器测试仍不能证明真实容器运行或模型质量。

阶段实现记录见 [Day 7–8 说明](docs/DAY7_DAY8_STATUS.md)。Day 7、Day 8 是原计划的阶段名称，实现日期为 2026-11-08。

## 本地 DeepSeek 搜索与总结

当 DDGS 无法取得搜索结果时，可显式使用 DeepSeek 官方 Search API 返回的正文完成 Agent2 验证。根目录 `.env` 中配置 `MAS_LLM_PROVIDER=deepseek`、`DEEPSEEK_API_KEY` 和账户支持的 `DEEPSEEK_MODEL`，然后在 PowerShell 运行：

```powershell
.\.venv\Scripts\python.exe .\scripts\run_agent2_deepseek.py --query "What is retrieval-augmented generation (RAG)?" --top-k 2
```

此入口加载当前项目根目录的 `.env`，最多调用两次研究模型和一次搜索接口；会产生所用服务的正常费用。搜索不自动重试，也不自动改用其他供应商。`STATUS: success`、非零 `SOURCES`、非空 `SUMMARY`、`IS_MOCK: False` 和空 `ERRORS` 表示这一次完整执行成功。`no_results` 或 `partial_success` 需要按实际输出判断，不能作为完整通过。加 `--json` 可查看全部结果。

实现复用 `ResearchAgent` 的查询生成、总结及引用编号校验；DeepSeek 检索词限制为 128 字符，问题仍可为 500 字符。只使用 API 的 `content` 字段作为正文，不将 `summary` 或 `snippet` 当作原文。每次最多返回 5 个来源，各自最多保留 4000 字符，HTTP 响应读取上限为 4 MiB；正文缺失、响应过大、请求失败均返回明确错误。

该入口返回单独的 **v1.3 本地响应**，见 [schema](schemas/research_deepseek_response.schema.json)。`url` 是供应商返回的来源地址；API 未提供最终跳转地址，因此 `final_url` 为 `null`，`provenance.final_url_verified` 为 `false`。`truncated` 表示本地是否截短供应商返回的正文，不保证供应商取得了完整网页。来源内容仍是不可信外部数据，引用有效也不等于结论已被独立核实。

默认 DDGS、v1.2 团队接口和 Docker worker 的凭据边界保持原状。本地 v1.3 结果不直接交给现有 v1.2 Searcher 校验器，也不启用检索历史。本地通过只说明该路径在此次查询下可用，不能替代团队容器验收。

接口参考：[DeepSeek Search & Fetch](https://api-docs.deepseek.com/guides/search/)、[Search 参数](https://api-docs.deepseek.com/api/search/)。

