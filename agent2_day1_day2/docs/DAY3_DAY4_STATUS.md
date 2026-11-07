# Day 3–4 完成情况

实现日期：2026-11-07。Day 3 和 Day 4 是十天计划中的阶段名称，不表示这次工作分布在两个自然日。

## Day 3：读取网页正文

- 新增 `PageFetcher` 和 `fetch_page`，返回结构化成功或错误信息。
- 提取 HTML 标题和正文，清理页面中的脚本、样式及导航等内容；支持纯文本响应。
- 限制页面响应大小、正文字符数和重定向次数，处理超时、HTTP 错误、空页及不支持的内容类型。
- 公网地址校验覆盖初始 URL 和重定向目标；抓取不使用浏览器登录态。
- 新增 `--url`，可以单独检查网页读取结果。

## Day 4：去重、过滤与排序

- URL 比较移除已知跟踪参数和片段，同时保留有意义的路径及查询差别。
- 抓取前去重，抓取后按最终 URL 再去重；空页和失败页面不会进入正文结果。
- 使用标题、摘要、正文的加权查询词覆盖率排序，支持英文与中文，同分保留原顺序。
- 新增 `RetrievalAgent.run(task)`、`retrieve_pages` 和 `--read-pages`，输出 v1.1 响应。
- 原 `WebSearchAgent` / `web_search` 的 v1.0 返回结构和搜索行为保持兼容。
- 新增单页和正文检索 JSON Schema，保留原请求 Schema。

## 验证范围

离线测试覆盖页面提取、限制和失败路径、URL 去重、稳定排序，以及从搜索到正文结果的组合流程。测试使用固定 provider/transport，不需要登录或外部 API key。完整命令见 [../tests/README.md](../tests/README.md)。

本次真实联网尝试记录在 [../evidence/day3_day4_live_attempt.json](../evidence/day3_day4_live_attempt.json)：DDGS 搜索成功返回 4 个候选，但 4 个页面均因 `DNS_ERROR` 未能读取；直接读取 Python 官方 tutorial 页面也返回 `DNS_ERROR`。因此，本环境尚未验证真实网页正文抓取成功，不能把离线测试通过写成联网抓取成功。

离线测试输出单独保存在 `evidence/`。Day 1–2 的 `unit_tests.txt`、`live_search.json` 和 `verification.txt` 保留为历史快照。

## 仍未完成

- CAMEL `MasAgent` / `MasToolkit` 适配，以及 Agent1 的实际路由联调。
- LLM 总结、memory/evolution 和 sandbox 执行。
- 需要登录、执行 JavaScript、解析 PDF 的网页读取。
- 全任务严格时间上限和最终课程评测。

交付继续放在 `agent2-web-search` 分支及草稿 [PR #4](https://github.com/blzxdh/MAIE5221-NLP-Pegasus/pull/4)。最终提交与下载核验由本次交付流程完成，阶段说明不将本地测试等同于已合并主分支。

最终离线验证：87 项测试全部通过（含原有 25 项搜索回归测试），完整输出见 [测试日志](../evidence/day3_day4_tests.txt)。
