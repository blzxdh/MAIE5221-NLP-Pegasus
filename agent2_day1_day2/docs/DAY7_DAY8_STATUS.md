# Day 7–8 完成情况

实现日期：2026-11-08。Day 7、Day 8 是原十天计划的阶段名称，不表示实际连续工作了两个自然日。

## Day 7：Memory / Evolution

- 新增 `HistoryStore`，原子保存有界 JSON 历史，记录查询、生成词、来源数量、失败域名、状态与耗时。
- 默认 Searcher 使用自己工作区中的 `memory/agent2_history.json`；独立研究接口需显式传 history。
- 相似查询读取近期非 mock 经验，仅在候选词面相关性相同的时候调整域名先后；不永久屏蔽站点、不改变 URL 安全校验。
- 提供窗口 Task Completion Rate、平均执行时间和 mock 数量，说明分母与成功条件。
- 日志损坏、超限或写入失败不覆盖已有证据；返回安全告警。
- 新增 `scripts/evaluate_searcher_memory.py`，用固定离线页面和模拟时间重现“写入历史→新实例读取→候选顺序改变”，明确不是实际网络收益测量。

## Day 8：Robustness / Sandbox

- 页面有限重试：只处理 timeout、DNS 和指定临时 5xx；不重试 403/429、TLS、非法/私网 URL。
- 增加检索软预算，在搜索、候选读取与跳转时检查剩余时间；可保留部分成功。
- 增加固定容器 worker、独立镜像和结构化请求/响应，搜索及正文抓取通过 searcher 专属执行器。
- 默认 Docker；显式 local 仅为可信调试。Docker 失败不自动降级，硬超时由执行器清理容器。
- 模型 API 调用仍在 host，模型密钥不传入检索容器；不执行网页代码或使用网页登录态。
- 同步团队上游 `9e27247` 的源码，再接入 Agent2；未合并该提交的 Git ancestry，分支仍显示落后 main 1 个提交。

## 验证范围

本轮运行 `python -m pytest -q -rs`：**341 passed、6 skipped，197 个 subtests 通过**，耗时 19.43 秒。6 个跳过项均为未开启的真实 Docker 测试（5 项已有测试、1 项新增 Agent2 worker 测试），不能计为真实容器验收通过。完整输出见 [测试日志](../evidence/day7_day8_tests.txt)。

[离线记忆演示记录](../evidence/day7_day8_memory_demo.json) 中 `demonstration_passed=true`：临时历史保存后由新实例重新读取，第二次在同相关性候选中先读取好站点并保留证据。页面、模型和耗时都是固定模拟值，不证明真实网络效果或加速。

验收覆盖历史新实例读取、相似查询候选顺序变化、过期/mock 历史不参与学习、损坏日志、并发写入、单站失败、受限重试、预算耗尽和部分返回；隔离测试覆盖工作区路径、跨 Agent 文件与 worker 调用边界。真实容器测试采用显式开关，不能把 mock 执行器测试计为真实 Docker 成功。

当前环境无 Docker CLI/socket，也没有 DeepSeek/HKGAI 密钥，因此本轮不能完成真实容器、真实模型和完整 Planner/Workforce 联网验收。此前正文 DNS 失败记录仍保留。新增策略只证明代码会使用检索经验，尚不能声称真实任务成功率已经提高。

## 下一阶段

在具备 Docker 和模型配置的环境完成联网联调，再用任务集检查摘要质量、引用支持程度、完成率及耗时。Day 9–10 的课程评测和最终交付仍待后续完成。分支保持 `agent2-web-search`，草稿 [PR #4](https://github.com/blzxdh/MAIE5221-NLP-Pegasus/pull/4) 不直接合并。
