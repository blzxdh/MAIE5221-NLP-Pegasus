# Agent2 接口 v1.0

## 请求

Agent1 调用 `WebSearchAgent().run(task)`，其中 `task` 是 Python 字典或由 JSON 解析得到的对象：

```json
{
  "task_id": "search_001",
  "query": "multi agent memory research",
  "context": "Find sources for our course project.",
  "top_k": 3
}
```

| 字段 | 约束 | 默认值 |
|---|---|---|
| `query` | 必填字符串；原始长度不超过 500；去除首尾空白后不能为空 | 无 |
| `task_id` | 字符串，最多 200 字符 | `""` |
| `context` | 字符串，最多 10000 字符；本阶段不参与搜索 | `""` |
| `top_k` | Python 整数 1–20；拒绝布尔值、字符串和浮点数 | `5` |

不接受未定义字段。`query` 去除首尾空白后传给 provider，`task_id` 原样返回。`context` 不进入 provider 调用，也不回显到结果中。

请求 Schema 位于 `schemas/search_request.schema.json`。JSON Schema 的 `integer` 按数值含义允许 `2.0`，而 Python 校验要求 `type(top_k) is int`；调用时应传 `2`。运行时校验以 `models.py` 为准。

## 响应

`run(task)` 和 `web_search(query, top_k)` 均返回以下结构。示例仅说明结构，不是真实检索记录：

```json
{
  "schema_version": "1.0",
  "task_id": "search_001",
  "status": "success",
  "query": "multi agent memory research",
  "results": [
    {
      "title": "Example result",
      "url": "https://example.com/article",
      "snippet": "An example snippet."
    }
  ],
  "execution_time": 1.23,
  "errors": [],
  "metadata": {
    "provider": "ddgs",
    "backend": "duckduckgo",
    "is_mock": false,
    "attempts": 1,
    "requested_top_k": 3
  }
}
```

`execution_time` 为秒，计入校验、provider 调用、重试等待和结果处理。`attempts` 是实际 provider 调用次数；输入无效时为 0，`requested_top_k` 为 `null`。

每条结果只有 `title`、`url`、`snippet`。摘要来自搜索引擎，不是网页全文或 LLM 总结。本阶段没有 `content`、`relevance_score`、`summary`，避免把未实现的数据当作有效证据。结果保持 provider 返回顺序；尚未额外实现 URL 去重和相关性排序。

| `status` | 含义 |
|---|---|
| `success` | 返回至少一条有效结果，已处理的数据中没有损坏行；少于 `top_k` 也可以成功 |
| `partial_success` | 返回至少一条有效结果，同时跳过损坏行 |
| `no_results` | provider 完成搜索但未返回结果，`errors` 为空 |
| `error` | 输入或配置无效、provider 失败，或返回的行全部无效 |

`top_k` 是最多返回多少条，不保证返回数量。拿到足够结果后停止处理其余行。

## 错误

错误采用 `{"code": "...", "message": "..."}`。当前内置错误码：

| 错误码 | 含义 |
|---|---|
| `INVALID_REQUEST` | 任务字段或类型不符合要求 |
| `INVALID_CONFIG` | 超时或重试配置无效 |
| `DEPENDENCY_MISSING` | 未安装 DDGS 或其必要依赖 |
| `TIMEOUT` | provider 报告超时 |
| `RATE_LIMITED` | provider 报告限流 |
| `PROVIDER_ERROR` | 搜索服务或未预期的 provider 错误 |
| `INVALID_RESPONSE` | provider 没有返回列表 |
| `INVALID_RESULT` | 单条结果缺字段、类型错误或 URL 无效 |
| `INVALID_TASK_FILE` | CLI 无法读取任务文件或解析 UTF-8 JSON |

不把 DDGS 的原始异常文本传入响应。某些底层网络或限流异常可能被 DDGS 汇总为 `PROVIDER_ERROR`，不保证所有 HTTP 状态都能单独识别。

`WebSearchAgent(timeout=10, max_retries=1)` 接受有限正数 `timeout`，范围为 `(0, 60]`；`max_retries` 只能为整数 0、1、2。仅 `retryable=True` 的 provider 错误会重试。内置适配器将超时标记为可重试，限流不立即重试。

CLI 成功或部分成功返回退出码 0，业务错误和无结果返回 1；命令行语法错误由 argparse 处理，通常返回 2。机器调用建议使用 Python 接口或 `--task`。
