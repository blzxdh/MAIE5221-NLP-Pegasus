# Agent2：Day 1–2 网页搜索模块

这是 MAIE5221 NLP Pegasus 项目中 Agent2 的独立基础版本，完成接口定义和关键词搜索工具。输入关键词，输出统一的标题、URL、摘要、错误和耗时。

最初 GitHub 连接器访问仓库返回 404；现已通过浏览器登录取得访问权限，并阅读 starter README，确认项目使用 CAMEL-AI 0.2.90、`MasAgent`、`MasToolkit` 和 `AgentRuntime`。本代码包以 `agent2_day1_day2/` 独立目录提交到 `agent2-web-search` 分支。

本模块尚未接入 `MasAgent`，未运行 starter，也未验证 Agent1 的实际调用。`WebSearchAgent` 只是同步调用的薄封装；自动生成 query、网页正文提取、LLM 总结、memory 和 sandbox 留到后续阶段。

## 先运行离线示例

需要 Python 3.10 或以上。解压后，在包含本 README 的目录打开 PowerShell：

```powershell
python -m agent2 --demo --query "multi agent memory" --top-k 2
```

该命令不需要安装第三方包，不访问网络。输出中的 `metadata.is_mock` 为 `true`，内容是固定示例，不能当作真实搜索证据。

## 运行真实搜索（Windows PowerShell）

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m agent2 --query "multi agent memory research" --top-k 3
```

也可以从 JSON 文件接收 Agent1 任务：

```powershell
.\.venv\Scripts\python.exe -m agent2 --task examples/search_task.json
```

`--task` 模式使用文件中的 `query`、`top_k` 和 `task_id`；命令行的 `--top-k`、`--task-id` 仅用于 `--query` 模式。

macOS / Linux 的对应命令：

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m agent2 --query "multi agent memory research" --top-k 3
```

真实搜索使用 `ddgs==9.16.1` 的 DuckDuckGo backend，无需 API key。本版本不调用 LLM。之后添加 LLM 时，按课程要求使用 DeepSeek 或 HKGAI。

搜索结果受网络、搜索引擎限流和索引变化影响。真实搜索失败会返回错误，不会自动替换成演示数据。`--timeout 10` 是 provider 的 I/O 超时配置，不是整个任务的严格时间上限；默认遇到可重试超时后最多重试一次。可用 `--max-retries 0` 关闭重试。

## Python 调用

```python
from agent2 import WebSearchAgent, web_search

response = web_search("multi agent memory research", top_k=3)

agent = WebSearchAgent()
response = agent.run({
    "task_id": "search_001",
    "query": "multi agent memory research",
    "context": "Find sources for our course project.",
    "top_k": 3,
})

if response["status"] in {"success", "partial_success"}:
    for item in response["results"]:
        print(item["title"], item["url"])
else:
    print(response["status"], response["errors"])
```

两个入口均返回完整 `dict`，结果列表位于 `response["results"]`。本阶段的 `context` 只做类型和长度校验，不发送给搜索 provider。

## 测试与验证

```powershell
python -m unittest discover -s tests -v
```

25 项离线单元测试通过，日志见 [evidence/unit_tests.txt](evidence/unit_tests.txt)。查询 `multi agent memory research` 的真实联网搜索返回 3 条结果，耗时约 5.59 秒，原始响应见 [evidence/live_search.json](evidence/live_search.json)。完整验证说明见 [evidence/verification.txt](evidence/verification.txt)。这些检查验证基础搜索链路，不表示已通过课程最终评测。

## 文件说明

| 文件 | 用途 |
|---|---|
| `agent2/models.py` | 输入校验 |
| `agent2/providers.py` | DDGS 适配和显式离线示例 |
| `agent2/search.py` | 搜索入口、格式统一、错误处理及计时 |
| `agent2/__main__.py` | CLI |
| `schemas/` | 请求与响应 JSON Schema |
| `examples/search_task.json` | 任务示例 |
| `tests/test_search.py` | 离线测试 |
| `docs/INTERFACE.md` | 给 Agent1 的接口约定 |
| `docs/INTEGRATION.md` | 接入 starter 的操作说明 |
| `docs/DAY1_DAY2_STATUS.md` | 完成情况及未验证事项 |

参考：[DDGS 9.16.1](https://pypi.org/project/ddgs/9.16.1/)、[DDGS 源码与使用说明](https://github.com/deedy5/ddgs)。
