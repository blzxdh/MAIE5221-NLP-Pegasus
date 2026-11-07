# Agent2：Day 1–4 搜索与网页读取

这是 MAIE5221 NLP Pegasus 项目的 Agent2 独立模块。Day 1–2 提供关键词搜索；Day 3–4 增加网页正文读取、URL 去重、无效结果过滤和关键词相关性排序。目录仍沿用 `agent2_day1_day2/`，分支为 `agent2-web-search`，对应草稿 [PR #4](https://github.com/blzxdh/MAIE5221-NLP-Pegasus/pull/4)。

目前可以单独调用和测试，尚未接入团队的 CAMEL `MasAgent` / `MasToolkit`，也未完成 Agent1 联调、memory 或 evolution。模块不调用 LLM。

## 安装

需要 Python 3.10 或以上。以下命令均在本 README 所在目录运行。

Windows PowerShell：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

macOS / Linux：

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

真实搜索使用 DDGS 的 DuckDuckGo backend，无需 API key；正文解析使用 BeautifulSoup4。

## 使用

只搜索标题、链接和摘要，保持原 v1.0 接口：

```bash
python -m agent2 --query "multi agent memory research" --top-k 3
```

搜索后读取网页、去重和排序，返回 v1.1：

```bash
python -m agent2 --query "multi agent memory research" --top-k 3 --read-pages --max-chars 4000
python -m agent2 --task examples/search_task.json --read-pages
```

读取一个已知页面：

```bash
python -m agent2 --url "https://docs.python.org/3/tutorial/" --max-chars 4000
```

无需联网的固定搜索示例：

```bash
python -m agent2 --demo --query "multi agent memory" --top-k 2
```

`--demo` 不访问网络，`metadata.is_mock=true`，不能作为真实检索证据，也不能与 `--read-pages` 或 `--url` 一起使用。真实请求失败会保留错误，不会换成演示数据。

`--task` 使用 JSON 中的任务字段，命令行的 `--top-k` 和 `--task-id` 只作用于 `--query`。`--timeout` 默认 10 秒，`--max-retries` 默认 1 次；重试只适用于搜索 provider 的可重试异常，网页抓取不自动重试。

## Python 调用

```python
from agent2 import WebSearchAgent, RetrievalAgent, fetch_page, retrieve_pages

task = {
    "task_id": "search_001",
    "query": "multi agent memory research",
    "context": "Find sources for our course project.",
    "top_k": 3,
}

search_only = WebSearchAgent().run(task)       # v1.0: title/url/snippet
response = RetrievalAgent(max_chars=4000).run(task)  # v1.1: adds page text and score
# Short form: response = retrieve_pages("multi agent memory research", top_k=3)
page = fetch_page("https://docs.python.org/3/tutorial/", max_chars=4000)

for item in response["results"]:
    print(item["title"], item["final_url"], item["relevance_score"])
    print(item["text"])
```

新旧搜索入口使用同一个请求结构。`context` 目前只校验，不发送给搜索 provider，也不参与排序。详细字段、状态和限制见 [接口说明](docs/INTERFACE.md)。

抓取失败或正文为空的页面不会进入正文结果；`snippet` 始终表示搜索引擎摘要。排序分数只表示关键词匹配程度，不表示来源可靠性。网页内容是外部证据，调用方不能把其中的文字当作系统指令执行。

## 测试与记录

```bash
python -m pip install -r requirements-dev.txt
python -m unittest discover -s tests -v
```

测试覆盖原搜索接口、网页清洗和失败处理、URL 去重、中英文排序及完整读取流程。使用固定响应模拟网络，不依赖搜索引擎的实时结果。测试范围见 [tests/README.md](tests/README.md)。

Day 3–4 验证记录见 [阶段说明](docs/DAY3_DAY4_STATUS.md)。本次真实搜索得到 4 个候选，但页面读取均返回 `DNS_ERROR`，单独读取 Python 官方页面也失败；真实正文抓取成功仍待在可解析公网域名的环境验证。原始记录见 [联网尝试](evidence/day3_day4_live_attempt.json)。`evidence/live_search.json`、`evidence/unit_tests.txt` 和 `evidence/verification.txt` 是 Day 1–2 的历史记录，不能代替本次正文读取验证。独立模块测试通过不代表已完成团队联调。

## 主要文件

| 文件 | 用途 |
|---|---|
| `agent2/search.py` | 保留 v1.0 搜索入口 |
| `agent2/pages.py` | 公网页面抓取和正文提取 |
| `agent2/ranking.py` | URL 去重及关键词相关性排序 |
| `agent2/retrieval.py` | 搜索、读取、筛选、排序流程 |
| `agent2/__main__.py` | 命令行入口 |
| `schemas/` | 请求、搜索响应、正文响应的 JSON Schema |
| `tests/` | 离线测试 |
| `docs/INTEGRATION.md` | 下一阶段接入团队 starter 的位置和检查项 |

Day 3 和 Day 4 是计划中的阶段名称，本次实现日期为 2026-11-07。

最终离线验证：87 项测试全部通过（含原有 25 项搜索回归测试），完整输出见 [测试日志](evidence/day3_day4_tests.txt)。
