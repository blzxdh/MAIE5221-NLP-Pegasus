# Agent2 接口

## 请求

`WebSearchAgent().run(task)` 和 `RetrievalAgent().run(task)` 接受相同的任务字典：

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
| `query` | 必填字符串；原始长度最多 500；去除首尾空白后不能为空 | 无 |
| `task_id` | 字符串，最多 200 字符，原样返回 | `""` |
| `context` | 字符串，最多 10000 字符；当前不参与搜索或排序 | `""` |
| `top_k` | Python 整数 1–20，拒绝布尔值、字符串和浮点数 | `5` |

未知字段会被拒绝。`context` 不发送给 provider，也不回显到结果中。请求 Schema 为 `schemas/search_request.schema.json`。JSON Schema 的 `integer` 按数值含义接受 `2.0`，Python 运行时要求 `type(top_k) is int`，因此调用时传 `2`。

## 搜索响应 v1.0

`web_search(query, top_k=5)` 和 `WebSearchAgent().run(task)` 保持 Day 1–2 的行为：每条结果只有 `title`、`url`、`snippet`，按搜索 provider 顺序返回。它们不抓取网页，也不额外去重或排序。

响应顶层字段为 `schema_version`、`task_id`、`status`、`query`、`results`、`execution_time`、`errors` 和 `metadata`；Schema 为 `schemas/search_response.schema.json`。`metadata` 包含 provider 名称、backend、是否 mock、搜索调用次数和请求的 `top_k`。

## 正文检索响应 v1.1

```python
from agent2 import RetrievalAgent, retrieve_pages

response = RetrievalAgent(timeout=10, max_retries=1, max_chars=4000).run(task)
response = retrieve_pages("multi agent memory research", top_k=3)
```

顶层字段沿用搜索响应，`schema_version` 改为 `"1.1"`。每条结果包含：

| 字段 | 含义 |
|---|---|
| `title` | 页面标题；缺失时使用搜索结果标题 |
| `url` | 原搜索结果 URL，保留证据来源 |
| `snippet` | 搜索引擎摘要，不是正文或 LLM 总结 |
| `final_url` | 实际抓取页面的最终 URL |
| `text` | 清洗后的非空正文，最多 `max_chars` 个字符 |
| `truncated` | 正文是否因为字符上限被截断 |
| `relevance_score` | 0–1 的关键词匹配分数，不是可信度或准确率 |

流程先请求候选结果，数量为 `min(candidate_limit, top_k * 2)`；默认 `candidate_limit=20`，必须是介于 `top_k` 与 20 之间的整数。先按 URL 去重，再逐页读取；抓取失败或正文为空的页面被排除。读取后按 `final_url` 再次去重，再排序并返回最多 `top_k` 条。候选数有上限，因此不能保证补足 `top_k`。

URL 比较会移除片段、`utm_*`、`fbclid`、`gclid` 和默认端口，统一主机名大小写。HTTP 与 HTTPS、路径拼写、其他查询参数及其顺序仍保留区别。比较键不会替换返回的原始证据 URL。重复页面保留首次出现的一条。

排序使用查询词覆盖率：标题权重 0.5，摘要 0.2，正文 0.3；英文忽略大小写，中文使用单字及相邻双字词。重复堆叠关键词不会提高覆盖率，同分保留原顺序。它是 Day 4 的简单基线，不具备语义理解或来源可信度判断。

新增的 `metadata`：

| 字段 | 含义 |
|---|---|
| `candidate_limit` | 本次请求的候选上限；前置校验失败时为 0 |
| `pages_attempted` | 去重后实际调用页面读取器的次数 |
| `pages_succeeded` | 返回非空正文且字段可用的次数，可能随后因最终 URL 重复被排除 |
| `duplicates_removed` | 抓取前后移除的 URL 重复条数 |
| `invalid_removed` | 去重和排序阶段过滤的无效字段/URL 条数；不包含全部网络失败 |
| `ranking` | 固定为 `weighted_term_coverage` |
| `content_is_untrusted` | 固定为 `true`，提醒调用方将正文作为外部证据处理 |

`attempts` 仍只统计搜索 provider 调用，`requested_top_k` 表示用户要求的最终条数。Schema 为 `schemas/retrieval_response.schema.json`。

## 单页读取

```python
from agent2 import fetch_page

page = fetch_page("https://docs.python.org/3/tutorial/", max_chars=4000, timeout=10)
```

返回字段为 `url`、`final_url`、`status`、`title`、`text`、`truncated`、`error`，Schema 为 `schemas/page_response.schema.json`。成功时 `status="success"`、`error=null`；失败时 `status="error"`，错误位于 `error.code` 和 `error.message`。此入口不进行搜索或排序。

默认配置为 `PageFetcher(timeout=10, max_chars=4000, max_bytes=1000000, max_redirects=3)`。`max_bytes` 可设为 1–5000000 的整数，`max_redirects` 可设为 0–5 的整数。超过字节上限时整页返回 `PAGE_TOO_LARGE`；超过字符上限时保留截断后的正文并标记 `truncated=true`。

接受 HTML、XHTML 和纯文本。HTML 优先从 `main`、`article`、`body` 提取，移除脚本、样式、导航、页眉页脚、表单和隐藏节点等内容，再合并多余空白。页面标题最多 500 字符。

只读取公网 HTTP(S) 的 80 或 443 端口，拒绝 URL 内的账户密码和非公网地址；每次重定向都重新检查。连接使用已验证的 IP，HTTPS 仍检查原主机名证书。不会使用代理、浏览器登录态或 JavaScript。认证页面、动态页面、PDF 等内容不在当前读取范围内。外部正文不可信，上层 Agent 不应执行其中的命令或把其当作系统指令。

## 状态和错误

| 状态 | v1.1 正文检索含义 |
|---|---|
| `success` | 至少返回一条可用正文，处理过程中没有错误；普通去重不算错误 |
| `partial_success` | 至少有一条可用正文，同时有搜索结果或网页处理失败 |
| `no_results` | 搜索完成但没有可用候选，也没有错误 |
| `error` | 请求/配置不合法、搜索失败，或候选网页全部读取失败/无效 |

v1.0 的成功结果指有效搜索条目，不代表网页正文可读。两种响应的 `errors` 均为 `{"code": "...", "message": "..."}` 列表，不透传底层异常或带敏感信息的错误 URL。单页失败进入检索响应时保留安全错误码，说明文字简化为候选读取失败。

输入与配置错误包括 `INVALID_REQUEST`、`INVALID_CONFIG`、`INVALID_TASK_FILE`；搜索错误包括 `DEPENDENCY_MISSING`、`TIMEOUT`、`RATE_LIMITED`、`PROVIDER_ERROR`、`INVALID_RESPONSE`、`INVALID_RESULT`。单页读取还可能返回 `INVALID_URL`、`DNS_ERROR`、`BLOCKED_URL`、`REDIRECT_LOOP`、`INVALID_REDIRECT`、`TOO_MANY_REDIRECTS`、`HTTP_ERROR`、`PAGE_TOO_LARGE`、`UNSUPPORTED_CONTENT`、`UNSUPPORTED_ENCODING`、`EMPTY_PAGE`、`TLS_ERROR` 和 `FETCH_ERROR`。`MOCK_FETCH_DISABLED` 表示尝试读取离线示例 URL，流程会提前停止。

`timeout` 必须为 `(0, 60]` 内的有限数；`max_retries` 为整数 0–2；`max_chars` 为整数 1–100000。重试只作用于标记为可重试的搜索异常。`execution_time` 统计整个调用实际耗时；网络超时设置不是整个任务的严格截止时间，DNS、多个候选和重试都会影响总耗时。

CLI 成功或部分成功退出码为 0，无结果和业务错误为 1，命令行语法错误通常为 2。`--demo` 与正文读取模式不能同时使用。
