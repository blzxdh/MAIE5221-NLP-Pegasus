# Agent2 接口

## 请求

`WebSearchAgent().run(task)` 和 `RetrievalAgent().run(task)` 接受下列任务字典。新增 `ResearchAgent().run(task)` 沿用相同字段，但 `top_k` 限为 1–5，`context` 会作为模型的上下文数据。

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
| `context` | 字符串，最多 10000 字符；v1.0/v1.1 不参与检索，v1.2 交给模型作为上下文 | `""` |
| `top_k` | Python 整数 1–20，拒绝布尔值、字符串和浮点数 | `5` |

未知字段会被拒绝。v1.0/v1.1 的 `context` 不发送给 provider，也不回显到结果中。请求 Schema 为 `schemas/search_request.schema.json`。JSON Schema 的 `integer` 按数值含义接受 `2.0`，Python 运行时要求 `type(top_k) is int`，因此调用时传 `2`。

## 搜索响应 v1.0

`web_search(query, top_k=5)` 和 `WebSearchAgent().run(task)` 保持 Day 1–2 的行为：每条结果只有 `title`、`url`、`snippet`，按搜索 provider 顺序返回。它们不抓取网页，也不额外去重或排序。

响应顶层字段为 `schema_version`、`task_id`、`status`、`query`、`results`、`execution_time`、`errors` 和 `metadata`；Schema 为 `schemas/search_response.schema.json`。`metadata` 包含 provider 名称、backend、是否 mock、搜索调用次数和请求的 `top_k`。

## 正文检索响应 v1.1

```python
from agent2 import RetrievalAgent, retrieve_pages

response = RetrievalAgent(timeout=10, max_retries=1, max_chars=4000,
                          page_retries=1, total_timeout=60).run(task)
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

排序使用查询词覆盖率：标题权重 0.5，摘要 0.2，正文 0.3；英文忽略大小写，中文使用单字及相邻双字词。重复堆叠关键词不会提高覆盖率，同分保留候选顺序。默认是 Day 4 的简单基线，不具备语义理解或来源可信度判断。Day 7 开启 history 后，仅在抓取前词面相关性相同的候选之间参考历史域名结果调整顺序；抓取后的正文排序公式不变。

新增的 `metadata`：

| 字段 | 含义 |
|---|---|
| `candidate_limit` | 本次请求的候选上限；前置校验失败时为 0 |
| `pages_attempted` | 实际开始读取的去重候选数；同一候选的重试不重复计数 |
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

输入与配置错误包括 `INVALID_REQUEST`、`INVALID_CONFIG`、`INVALID_TASK_FILE`；搜索错误包括 `DEPENDENCY_MISSING`、`TIMEOUT`、`RATE_LIMITED`、`PROVIDER_ERROR`、`INVALID_RESPONSE`、`INVALID_RESULT`。单页读取还可能返回 `INVALID_URL`、`DNS_ERROR`、`BLOCKED_URL`、`REDIRECT_LOOP`、`INVALID_REDIRECT`、`TOO_MANY_REDIRECTS`、`HTTP_ERROR`、`HTTP_TRANSIENT_ERROR`、`BUDGET_EXHAUSTED`、`PAGE_TOO_LARGE`、`UNSUPPORTED_CONTENT`、`UNSUPPORTED_ENCODING`、`EMPTY_PAGE`、`TLS_ERROR` 和 `FETCH_ERROR`。`MOCK_FETCH_DISABLED` 表示尝试读取离线示例 URL，流程会提前停止。

`timeout` 必须为 `(0, 60]` 内的有限数；`max_retries` 为整数 0–2，控制搜索 provider 重试；`max_chars` 为整数 1–100000。Day 8 新增 `page_retries`（整数 0–2，默认 1）和 `total_timeout`（`(0,300]` 秒，默认 60）。页面仅对 `TIMEOUT`、`DNS_ERROR`、`HTTP_TRANSIENT_ERROR`（HTTP 500/502/503/504）重试；403/429、TLS 校验失败、私网/非法 URL 等不重试。

每次搜索尝试、网页读取及重定向检查剩余预算；耗尽时不启动下一个候选，保留已取得的页面并返回 `BUDGET_EXHAUSTED`。`execution_time` 统计实际调用耗时。host 的预算是软调度截止时间，系统 DNS 或注入实现可能超时返回；Docker worker 的命令级硬超时由执行器另行负责，不能把两者混同。

CLI 成功或部分成功退出码为 0，无结果和业务错误为 1，命令行语法错误通常为 2。`--demo` 与正文读取模式不能同时使用。

## 研究响应 v1.2（Day 5）

```python
from agent2 import ResearchAgent, research

result = ResearchAgent().run(task)
result = research(task)
```

请求 Schema 为 `schemas/research_request.schema.json`。`query` 此时表示用户的研究问题或目标，模型会据此生成 `generated_query`；`context` 作为上下文数据交给模型。其余输入限制不变，但 `top_k` 仅接受整数 1–5。直接调用 `ResearchAgent` 不接受 `type`；委派入口会移除合法的 `type` 再调用研究流程。

| 顶层字段 | 含义 |
|---|---|
| `schema_version` | 固定为 `"1.2"` |
| `task_id`、`query` | 原任务标识和研究问题 |
| `generated_query` | 模型生成的实际搜索词，最多 500 字符 |
| `evidence_summary` | `[{statement, citations}]`，每条结论引用来源 ID |
| `sources` | 已抓取、清洗并筛选的页面，编号为 `S1`、`S2` 等 |
| `errors` | 安全的错误码和说明列表 |
| `status` | `success`、`partial_success`、`no_results` 或 `error` |
| `execution_time` | 此次完整研究调用耗时，单位为秒 |
| `metadata` | 模型调用及证据处理信息 |

每个 source 包含 `source_id`、`title`、`url`、`final_url`、`text`、`truncated`、`relevance_score`。URL 和来源 ID 由代码从检索结果产生，不让模型自行填写。最多 5 个来源，正文每页最多 4000 字符；未成功抓取的页面不会作为正文证据，搜索引擎摘要不会冒充正文。

`evidence_summary` 成功时包含 1–8 条结论。每条 `statement` 非空且最多 1500 字符，`citations` 为 1–5 个不重复的现有来源 ID。无引用、未知 ID、错误 JSON 或额外输出字段会返回 `INVALID_SUMMARY_OUTPUT`。这些检查验证引用结构，不能保证结论与原文完全一致，也不能替代事实核查。

`metadata` 字段为：

| 字段 | 含义 |
|---|---|
| `model` | 模型适配器名称 |
| `model_calls` | 调用 `complete` 的次数，正常 2 次、最多 5 次，失败尝试也计数 |
| `is_mock` | 模型是否明确标记为离线示例/测试模型 |
| `requested_top_k` | 请求的来源数；输入无效时可能为 `null` |
| `sources_used` | 已接收的可用来源数量，不表示每个来源都被最终结论引用 |
| `retrieval_status` | 检索阶段状态，未进入检索时为 `not_started` |
| `content_is_untrusted` | 固定为 `true` |

正常研究执行两次模型 completion：第一次生成查询，第二次综合证据。查询阶段最多尝试两次，摘要阶段最多三次，总计最多五次；这允许摘要从“超时 → 格式或引用无效 → 修复成功”中恢复。修复提示只加入固定错误类别，不重放模型的无效输出或底层异常；摘要重试复用已抓取的来源，不重复检索。每次修复后仍严格检查字段、长度和引用，持续失败则返回错误；配置或输入错误不反复尝试。已恢复的模型错误不留在最终 `errors` 中，失败尝试仍计入 `model_calls`，检索等未恢复错误继续保留。

没有可用页面时不调用总结模型。默认 `CamelResearchModel` 使用独立会话、无工具、30 秒 completion 超时；可设置为 `(0,60]` 秒，SDK 超时统一标记为 `MODEL_TIMEOUT`。每次真实调用创建并关闭独立客户端，底层 SDK 重试关闭。模型响应最多接受 16000 字符。仅兼容一个完整的 JSON 代码围栏（大小写、CRLF 或 LF），不接受 JSON 前后的解释文字。页面抓取、最多五次 completion 和连接清理各有自己的预算，因此这不构成完整研究任务的严格截止时间。

成功状态的含义：`success` 表示生成了带合法引用的摘要且无处理错误；`partial_success` 表示有合法摘要但有检索或历史存储等处理错误；`no_results` 表示搜索无结果且没有其他错误；`error` 表示输入、模型、检索或总结失败。总结失败时可能仍保留已取得的 `sources`，但不能将其当作成功摘要。

新增错误包括 `MODEL_CONFIG_ERROR`、`MODEL_INPUT_ERROR`、`MODEL_RESPONSE_ERROR`、`MODEL_TIMEOUT`、`MODEL_ERROR`、`INVALID_QUERY_OUTPUT`、`INVALID_SUMMARY_OUTPUT`、`MOCK_EVIDENCE_REJECTED`、`INVALID_SOURCE`、`NO_READABLE_SOURCES` 和 `RETRIEVAL_ERROR`。完整响应约定见 `schemas/research_response.schema.json`。

## Agent1 委派与 CAMEL（Day 6）

`dispatch_search_task(task, searcher)` 或 `searcher.run(task)` 接受上述研究字段及可选 `type`。允许 `web_search`、`search`、`research`、`find`，默认是 `web_search`；这四种类型都委派给完整 v1.2 研究流程，不是 v1.0 的低层关键词工具。其他类型返回 `UNSUPPORTED_TASK`，不调用模型或网络。

`SearcherAgent.execute_task(task)` 接受不含 `type` 的研究请求。runtime 配置或 policy 任一禁止联网时返回 `NETWORK_DISABLED`。每次执行记录一个 episode，以实际结果和引用判断成功/失败；不因模型写出流畅文字就记为成功。

团队入口允许较长的自然语言研究任务：超过 500 字符时，把开头作为有界查询锚点，并将完整原任务连同已有上下文、父任务信息放入 `context`。生成查询和综合证据两轮都能看到完整要求，不能仅截掉任务尾部。合并后的 context 超过 10000 字符时明确返回 `INVALID_REQUEST`，不调用模型。此适配不放宽低层搜索词或直接 `ResearchAgent.run()` 的 500 字符合同；实际 `generated_query` 仍须满足 500 字符限制。响应 `query` 为适配后的锚点，原任务由群聊记录保留。

`step` / `astep` 返回 CAMEL `ChatAgentResponse`；消息中的 `TaskResult.content` 是 v1.2 JSON，`failed` 由实际证据状态产生。`msg.parsed` 与 JSON 文本中的失败标记保持一致。`clone` 重建工具并保留同一 searcher runtime，其他 Agent 的 runtime/记忆不共用。

原 `SearchTools.web_search(query, k=5)` 仍返回列表，`fetch_page(url, max_chars=4000)` 仍返回字符串。后者成功为正文，失败为含 `error` 的 JSON 字符串；需要完整状态和来源信息时应使用研究入口，不应通过字符串内容猜测研究成功与否。


## 检索历史（Day 7）

```python
from agent2.history import HistoryStore
from agent2.research import ResearchAgent

history = HistoryStore("data/agent2_private/memory", max_entries=100)
result = ResearchAgent(history=history).run(task)
print(history.metrics())
print(history.plan(task["query"]))
```

独立 `ResearchAgent()` 默认没有持久历史；团队默认 Searcher 在自己的工作区中创建 `memory/agent2_history.json`。历史不加入 v1.2 响应字段，现有 Schema 保持有效。

文件格式为 `schema_version="1.0"`、`records`、`metrics`。默认保留最近 100 条，`max_entries` 可设为 1–200，文件最多 2 MB。每条记录包含：

| 字段 | 含义 |
|---|---|
| `recorded_at` | 写入时的 UTC 时间 |
| `query`、`generated_query` | 最多 500 字符，URL 简化为 origin，可识别凭据模式脱敏 |
| `status`、`success` | 实际状态；有非空来源和合法编号引用的成功/部分成功才算完成 |
| `execution_time` | 研究流程记录的秒数 |
| `is_mock`、`error_codes`、`source_count` | mock 标记、安全错误码及来源数量 |
| `outcomes` | 最多 20 项 `{domain, origin, success, error_code}` |

不保存页面正文、摘要全文、URL 路径、查询参数或 fragment。凭据脱敏是预防措施，不能保证识别任意秘密，输入任务仍不应携带密钥。

`plan(query)` 返回 `preferred_domains`、`deprioritized_domains`、`episodes_considered`。它忽略 mock、超过 30 天或明显未来的记录，选择最多 20 条词面相似历史；每域参考最近 3 次任务的可读结果，各列表最多 10 个域名。相似度是查询词集合的 Jaccard 至少 0.25，交集还需达到 `min(2, 当前查询词数)`。一条任务中同域有可读页面即记一次成功，不能靠重复 URL 放大权重。提示仅用于同相关性候选的顺序，不构成可信度分数或永久封禁。

`RetrievalAgent(..., history=history).run(task, observations=[])` 可将本次实际尝试的结果追加到调用者列表，格式为 `{url, success, error_code}`。每个候选重试结束后记录一次，成功跳转可额外记录目标 URL；未执行的候选不记作站点失败。该列表只用于内部衔接，保存时会缩减为 origin。

| `metrics()` 字段 | 定义 |
|---|---|
| `recorded_tasks` | 当前保留窗口中成功写入的尝试数，包含无效请求、模型失败和 mock |
| `completed_tasks` | 状态成功/部分成功，且有来源及合法引用的记录数 |
| `task_completion_rate` | `completed_tasks / recorded_tasks`；空窗口为 0 |
| `mean_execution_time` | 保留窗口的平均执行秒数；空窗口为 0 |
| `mock_tasks` | 上述记录中的 mock 数量 |

这是窗口运行统计，不是独立评测集准确率。模型或 runtime 在进入研究流程前就初始化失败的调用可能没有历史记录。

历史通过原子替换保存，并使用线程锁和跨进程锁。拒绝符号链接路径；POSIX 使用目录描述符和 `O_NOFOLLOW`，Windows 下仍要求历史根目录不被不可信进程修改。损坏或超限文件保留，不自动覆盖。读取失败返回 `HISTORY_READ_ERROR` 后沿用默认候选顺序；写入失败返回 `HISTORY_WRITE_ERROR`，保留现有证据，原 `success` 调整为 `partial_success`。

## 容器检索（Day 8）

`SandboxSearchBackend(runtime, history=None)` 将 `run`（v1.1）、`search`（v1.0）、`fetch`（单页响应）送到固定 worker。默认团队调用使用 Docker，只挂载 searcher 工作区；LLM 在 host，模型密钥不传容器。worker 的临时请求文件使用独立任务目录，stdout 响应按结构、大小和请求 ID 校验；不能提供任意命令或跨工作区路径。

`--backend local` 是显式可信调试选项，不能作为隔离验收。容器启动、执行、超时或响应校验失败时返回结构化错误，不自动 host 重试。镜像、资源与真实测试命令见 [沙箱说明](../../docs/AGENT2_SANDBOX.md)。
