# Agent2 检索执行环境

团队默认入口将搜索和正文读取交给 searcher 容器中的固定 worker。模型查询生成与证据总结仍由 host 调用 DeepSeek/HKGAI。独立 `python -m agent2` 入口在 host 执行，不属于容器模式。

## 构建和运行

先启动 Docker Linux 引擎，在仓库根目录运行：

```bash
docker build -t maie5221-mas-sandbox:latest -f src/mas/sandbox/Dockerfile .
docker build -t maie5221-agent2-sandbox:latest -f agent2_day1_day2/Dockerfile .
python -m pip install -e ".[dev]"
python scripts/run_searcher.py --query "persistent agent memory" --top-k 3 --backend docker
```

第一条构建团队基础镜像，第二条增加 Agent2 固定 worker 及搜索/HTML 依赖。`configs/agents.yaml` 的 `sandbox.searcher_image` 指向 Agent2 镜像；其他 Agent 继续使用自己的配置或原默认镜像。运行任务时不会自动拉取或构建镜像。

模型凭证只配置在 host 环境或本地 `.env`。不要写进任务 JSON、镜像、工作区文件或 Git。

## 文件和进程边界

`AgentRuntime("searcher", backend="docker")` 使用自己的工作区和执行器。容器只挂载该工作区，不挂载其他 Agent 的目录，也不挂载 Docker socket。执行器按团队策略限制 CPU、内存和进程数，使用非 root 用户，移除 capabilities 并设置 `no-new-privileges`。

适配器为每次调用建立独立临时目录和 `request.json`，执行固定 worker，使用 JSON 传参；结果经 stdout 返回，按大小、结构与本次请求 ID 校验。网页和模型不能提供 shell 命令或任意输入路径，前次响应不能冒充本次结果。

默认历史文件是 searcher 工作区下的 `memory/agent2_history.json`。历史只保存查询、执行状态和缩减后的来源 origin，不保存网页正文。其他 Agent 的历史不会被默认读取；共享结果由 Agent1 的结构化委派接口传递。

worker 只做 HTTP(S) 检索和文本提取，不执行 JavaScript、不使用浏览器登录态。每次连接/跳转仍校验公网地址与 HTTPS 证书。容器网络开启不等于来源可信，页面文本始终作为不可信数据。

## 超时和失败

独立 `RetrievalAgent` 默认有 60 秒软调度预算。容器适配器从 runtime 命令预算预留收尾时间：默认硬上限 60 秒时，worker 的检索软预算为 58 秒。截止后不启动新候选或重试，已经取得的正文可形成部分成功。host 系统 DNS 或注入实现不能由软预算强制终止。

Docker 执行器另有命令级硬超时；命令超时会清理整个容器，包括其中的子进程。该计时不包含 Docker 启动或 host 模型调用，不是整次研究的总硬截止。下一次执行可重新创建容器。Docker、镜像、worker 或响应失败都返回错误，不自动改用 host。

常见错误为 `SANDBOX_UNAVAILABLE`、`SANDBOX_TIMEOUT`、`SANDBOX_WORKER_ERROR`、`SANDBOX_CONFIG_ERROR` 和 `INVALID_WORKER_RESPONSE`。错误不会透传底层异常、stderr 或模型密钥。

显式调试入口：

```bash
python scripts/run_searcher.py --query "persistent agent memory" --backend local --data-root data/agent2_debug
```

local 仅用于可信代码调试，没有容器文件系统或资源隔离。不能把 local 测试当作 Docker 验收。`--data-root` 指定 runtime 数据根目录，任务工作区仍按 Agent 分开。

## 验证

离线测试：

```bash
python -m pytest -q -rs
```

本轮验证固定命令、路径隔离、失败不回退、超时处理和响应校验。构建好上述镜像并启动 Docker 后，可显式开启真实容器测试：

```bash
MAS_DOCKER_TESTS=1 python -m pytest -q tests/test_search_sandbox.py
```

PowerShell 中先运行 `$env:MAS_DOCKER_TESTS="1"`，再运行 `python -m pytest -q tests/test_search_sandbox.py`。该 worker 不需要模型密钥；真实网页连通性和模型总结另行验证。

当前执行环境没有 Docker CLI/socket，无法完成真实容器验收。模型密钥也未配置，真实模型、网页和完整 Workforce 流程仍需在本地实测。测试日志中需明确区分离线固定响应、mock 执行器和真实容器三种证据。
