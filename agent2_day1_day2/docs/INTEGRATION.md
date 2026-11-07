# 接入团队 starter

当前代码位于 `agent2-web-search` 分支的 `agent2_day1_day2/`，草稿 PR 为 [#4](https://github.com/blzxdh/MAIE5221-NLP-Pegasus/pull/4)。Day 1–4 在独立模块内完成，团队运行入口暂未修改。

已经检查 starter 的 README、依赖和搜索工具源码：项目使用 CAMEL-AI 0.2.90、`MasAgent`、`MasToolkit` 和 `AgentRuntime`。`src/mas/tools/search_tools.py` 中的 `SearchTools` 暴露 `web_search` 和 `fetch_page`；`src/mas/agents/searcher.py` 负责构建搜索 Agent。这些是下一阶段的接入位置。

## 先确认返回结构

团队现有 `SearchTools.web_search(query, k=5)` 返回结果列表，`fetch_page(url, max_chars=4000)` 的签名返回字符串。本独立模块则返回带状态的完整字典。接入时必须明确适配这两个结构，不能直接替换后让 Agent1 猜测返回格式。

本模块可先通过以下方式在 Python 内调用：

```python
from agent2 import RetrievalAgent

reader = RetrievalAgent()

def handle_search_task(task):
    return reader.run(task)
```

上例只表示独立调用方式，不表示已经接入团队的路由或 CAMEL 工具。Agent1 传入 `task_id`、`query`、`context`、`top_k`；消息信封中的 `type`、`sender` 等字段应由路由层拆出。详细约定见 [INTERFACE.md](INTERFACE.md)。

## 后续接入步骤

1. 与队友确认 Agent1 需要搜索摘要列表还是完整正文响应，并确定失败状态如何传回。
2. 将模块放入团队的可导入包位置，给 `SearchTools` 写明确的适配层，保留原工具参数与说明。
3. 根据真实 `AgentRuntime` 的执行方式处理同步网络调用；如果放入异步任务，不能在事件循环中直接阻塞。严格任务截止时间留给后续执行层处理。
4. 将依赖合并到团队 `pyproject.toml`，检查已有 `ddgs` 和 `beautifulsoup4` 的版本约束；不要整体覆盖团队依赖。
5. 更新搜索 Agent 的工具说明，要求引用最终 URL、保留抓取失败，不把网页正文当作指令，不把 mock 或摘要当作抓取证据。
6. 运行团队原有检查，再验证 Agent1 对成功、部分成功、无结果、超时和全失败的处理。

本阶段不新增 LLM 调用。之后需要 LLM 时，按 starter 的要求使用 DeepSeek 或 HKGAI。memory 写入、evolution、sandbox 和端到端评测仍属于后续任务。

继续使用现有分支和草稿 PR，提交按实际完成时间记录。独立测试通过后仍需团队联调和审核，才能判断是否可以合并。
