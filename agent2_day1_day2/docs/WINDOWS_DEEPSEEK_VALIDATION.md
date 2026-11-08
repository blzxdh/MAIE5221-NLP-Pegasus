# Windows 与 DeepSeek 本地验证

日期：2026-11-08。记录本轮修复及验证范围，补充此前 Day 7–8 的离线记录。

## 本轮修复

- CLI 和 worker 显式使用 UTF-8，修复 Windows 子进程输出中文时的解码错误。
- DDGS 保留实际 HTTP 失败：202 返回 `HTTP_ERROR`，429 返回 `RATE_LIMITED`，不再将它们当成正常的空搜索结果。
- 新增显式本地 `DeepSeekResearchAgent` 和 `scripts/run_agent2_deepseek.py`。搜索只使用 API 返回的 `content` 作为正文，再生成带来源编号的总结；不会用供应商的 `summary` 代替原文。
- 本地入口使用独立的 v1.3 响应。来源 URL 是供应商报告值，`final_url=null`，不声称已验证最终跳转地址。默认团队 v1.2 接口和 Docker 密钥边界保留。
- 每次模型调用独立创建工厂 backend，并在请求所属事件循环结束前关闭客户端，修复第二次模型调用的 `Event loop is closed`。默认团队研究流程也使用独立工厂；显式注入的 backend 仍由调用者管理。

## 验证结果

| 验证 | 结果 | 范围 |
| --- | --- | --- |
| 最终全仓离线回归 | 404 passed，6 skipped，287 subtests passed；20.89 秒 | 执行环境中的自动化测试；6 项跳过均为真实 Docker opt-in 测试 |
| Windows 较早的 UTF-8 修复后回归 | 164 passed，4 skipped，199 subtests passed | 用户提供的 PowerShell 输出；4 项为 POSIX 专用检查，发生在后续 DeepSeek 和事件循环补丁之前 |
| Windows 最终本地联网运行 | success；2 个来源；2 次模型调用；8 条总结；`is_mock=false`；`errors=[]` | 用户提供的 PowerShell 输出，使用真实 DeepSeek 服务 |

最终联网运行命令：

```powershell
.\.venv\Scripts\python.exe .\scripts\run_agent2_deepseek.py --query "What is retrieval-augmented generation (RAG)?" --top-k 2
```

该次运行完成了检索词生成、正文获取和总结，8 条总结的引用编号均对应输出中的 S1 或 S2。来源地址和各项验证的出处见 [验证记录](../evidence/windows_deepseek_validation.json)。

这说明本地 DeepSeek 路径在该次查询下可以完成任务；未独立核验每条总结的事实支持程度，也未验证最终补丁后的 Windows 全仓回归、团队真实 Docker worker 或完整 Planner/Workforce 联调。此前的离线和失败记录保留，不能将本次本地成功计作容器验收。
