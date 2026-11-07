# Agent1 / CAMEL 接入

代码继续使用 `agent2-web-search` 和草稿 [PR #4](https://github.com/blzxdh/MAIE5221-NLP-Pegasus/pull/4)。Day 5–6 已提供研究流程、结构化委派及 CAMEL worker 适配，原 v1.0/v1.1 接口保留。

## 安装和委派

在仓库根目录安装：

```bash
python -m pip install -e ".[dev]"
```

`pyproject.toml` 将 `src/mas` 和现有目录中的 `agent2` 一起安装，不需要维护两份搜索实现。

Agent1 已有任务字典时，可直接调用：

```python
from mas.agents.searcher import build_searcher
from mas.core import AgentRuntime
from mas.orchestration.search_handoff import dispatch_search_task

with AgentRuntime("searcher") as runtime:
    searcher = build_searcher(runtime)
    result = dispatch_search_task({
        "type": "research",
        "task_id": "planner-search-01",
        "query": "Find sources on persistent memory for LLM agents",
        "context": "Compare approaches for the course project.",
        "top_k": 3,
    }, searcher)
```

允许的 `type` 为 `web_search`、`search`、`research`、`find`；其他类型会直接拒绝。返回完整 v1.2 字典。Agent1 应检查 `status`，通过 `citations` 中的来源 ID 查 `sources`，并保留失败和不确定性。

命令行等价入口：

```bash
python scripts/run_searcher.py --task agent2_day1_day2/examples/research_task.json
```

该脚本只创建 Searcher，不启动完整 Planner 或其他 worker。成功/部分成功退出码为 0，业务失败为 1；任务文件或模型设置错误会返回结构化错误。模型凭证使用环境变量；脚本支持本地 `.env`，不要把密钥放入任务文件或提交到 Git。

## Workforce 的接入点

`src/mas/agents/__init__.py` 的现有 `BUILDERS` 已注册 `build_searcher`。`build_workforce` 会使用这个构建函数产生的 SearcherAgent，无需给 planner 换一个实现。

- `SearcherAgent.step` / `astep` 执行有界研究流程，并返回 CAMEL 的 `ChatAgentResponse` / `TaskResult`。
- 适配器根据已核对的 CAMEL 0.2.90 `PROCESS_TASK_PROMPT` 提取子任务，父任务及依赖结果作为有长度限制的不可信上下文。
- `TaskResult.failed` 由摘要和有效来源判断，消息文本和 `parsed` 保持一致。
- `astep` 把同步搜索放到线程中，避免阻塞事件循环；取消等待不保证立刻终止所有底层 DNS/网络操作。
- `clone` 重建工具并清空上次结果；同一 runtime 的调用串行，以免共享 episode 存储交错写入。

离线测试使用真实 CAMEL `SingleAgentWorker` 的两种结构化输出处理路径，但固定模型和网页响应。它验证 worker 协议和委派调用，并不证明真实 Planner 会正确拆解所有任务，也不代表完整 Workforce 联网验收已通过。

## 搜索工具和环境边界

`SearchTools` 已将原 TODO 替换为现有搜索/网页读取模块，并保持原来的列表与字符串返回签名。runtime 的 `config.network` 和 `policy.cfg.network` 都必须允许联网。

正文抓取是宿主进程中的受限 HTTP(S) 读取，不是通过 Docker 执行页面代码。它不会运行 JavaScript、使用网页登录态或执行网页中的指令。不要将此接入描述为已经完成独立容器内检索或完整 sandbox 验收。

本次核对到 `main` 新增 `9e27247`（Docker 默认值与执行环境清理）。当前功能分支没有完整合并这项上游更新；本次没有覆盖团队 `src/mas/main.py`、runtime 或 executor。仅同步了该提交已有的 `test_policy_executor.py` 参数化命令调用修复。后续合并主分支更新时，应重新跑团队测试和真实容器检查。

## 还需验证

1. 在本地配置 DeepSeek/HKGAI 后跑真实研究任务，检查查询质量、网页可读性和引用是否支持结论。
2. 在完整 Workforce 中检查真实任务拆解、分配、失败重试与结果汇总。
3. 补齐严格任务截止时间、容器内执行设计、memory/evolution 及课程最终评测。

当前 episode 记录属于接入所需的基本执行记录，不等于已经完成后续记忆演化机制。保持草稿 PR，完成上述联调后再判断是否适合合并。
