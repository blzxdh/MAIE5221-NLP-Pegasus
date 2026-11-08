# Agent1 / CAMEL 接入

代码继续使用 `agent2-web-search` 和草稿 [PR #4](https://github.com/blzxdh/MAIE5221-NLP-Pegasus/pull/4)。Day 1–8 已提供研究流程、结构化委派、CAMEL worker 适配、检索历史和容器 worker，原 v1.0/v1.1/v1.2 接口保留。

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

with AgentRuntime("searcher", backend="docker") as runtime:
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
python scripts/run_searcher.py --task agent2_day1_day2/examples/research_task.json --backend docker
```

运行前按 [沙箱说明](../../docs/AGENT2_SANDBOX.md) 构建团队基础镜像和 Agent2 镜像。该脚本只创建 Searcher，不启动完整 Planner 或其他 worker。成功/部分成功退出码为 0，业务失败为 1；任务文件或模型设置错误会返回结构化错误。模型凭证使用环境变量；脚本支持本地 `.env`，不要把密钥放入任务文件或提交到 Git。

## Workforce 的接入点

`src/mas/agents/__init__.py` 的现有 `BUILDERS` 已注册 `build_searcher`。`build_workforce` 会使用这个构建函数产生的 SearcherAgent，无需给 planner 换一个实现。

- `SearcherAgent.step` / `astep` 执行有界研究流程，并返回 CAMEL 的 `ChatAgentResponse` / `TaskResult`。
- 适配器根据已核对的 CAMEL 0.2.90 `PROCESS_TASK_PROMPT` 提取子任务，父任务及依赖结果作为有长度限制的不可信上下文。
- `TaskResult.failed` 由摘要和有效来源判断，消息文本和 `parsed` 保持一致。
- `astep` 把同步搜索放到线程中，避免阻塞事件循环；取消等待不保证立刻终止所有底层 DNS/网络操作。
- `clone` 重建工具并清空上次结果；同一 runtime 的调用串行，以免共享 episode 存储交错写入。

离线测试使用真实 CAMEL `SingleAgentWorker` 的两种结构化输出处理路径，但固定模型和网页响应。它验证 worker 协议和委派调用，并不证明真实 Planner 会正确拆解所有任务，也不代表完整 Workforce 联网验收已通过。

## 搜索工具和环境边界

`SearchTools` 保持 `web_search` 返回列表、`fetch_page` 返回字符串的签名。默认 Searcher 的检索流程与这些工具都经过 `SandboxSearchBackend`，在 searcher 自己的容器内运行固定 worker。runtime 的 `config.network` 和 `policy.cfg.network` 都必须允许联网。

模型 API 请求在 host，容器不接收 DeepSeek/HKGAI 密钥。容器只挂载自己的工作区；`configs/agents.yaml` 的 `sandbox.searcher_image` 指定 Agent2 镜像，不改变 coder 镜像。Docker 失败不自动回退。

`backend="local"` / CLI `--backend local` 是显式的可信调试选项，不提供容器隔离。直接使用独立 `agent2` 模块也在 host。无论在哪执行，正文仍是外部数据：不运行 JavaScript，不使用网页登录态，不执行网页中的指令。

本轮同步团队 `main` 的 `9e27247` 源码（Docker 后端与生命周期更新），再接入 Agent2 worker；没有合并该提交的 Git ancestry，因此分支仍显示落后 main 1 个提交。上游测试结果属于团队历史记录，本轮验收以自己的测试日志为准。

## 独立历史

默认 Searcher 的 `history` 位于 `runtime.workspace.root / "memory"`，文件名为 `agent2_history.json`。该历史保存查询、状态、耗时及域名读取结果，现有 runtime memory 继续保存 episode。

历史只为相似查询提供域名顺序提示，且只打破候选词面相关性的平局。不会把旧页面正文重新当作新证据，也不会把域名可读率当作可信度。独立 `ResearchAgent(history=HistoryStore(root))` 可显式启用相同机制；没有传 history 时不创建持久日志。自定义 retriever 如需参与学习，应支持 `run(task, *, observations=list)` 并提供本次真实读取结果。

## 还需验证

1. 在本地启动 Docker，运行真实容器隔离与超时测试。
2. 配置 DeepSeek/HKGAI 后运行真实研究任务，检查查询质量、网页可读性和引用支持程度。
3. 在完整 Workforce 中检查任务拆解、委派、失败处理和结果汇总，并完成课程评测。

当前环境无 Docker 引擎和模型密钥，因此不能将离线验证描述为以上实测全部通过。PR 保持草稿。
