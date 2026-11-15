# Agent 3 最小执行前置

本次只补执行底座，不实现 Agent 3 的写代码、测试修复循环或 GitHub 推送业务。LLM API 与 GitHub Token 可以保持为空，不依赖其他 agent 联调。

更新：以上为前置修复阶段的范围记录。后续 Agent 3 业务框架及专用 Git 推送通道现已实现，最新运行方式与边界见 [AGENT3.md](AGENT3.md)。

## 运行与验证

先启动 Docker Desktop 的 Linux 容器引擎，然后在项目目录构建镜像。构建上下文只包含沙箱目录，不发送项目代码、`.env` 或 `.venv`。

```powershell
docker build -t maie5221-mas-sandbox:latest src/mas/sandbox
./.venv/Scripts/python.exe -m pytest -q tests/test_docker_executor.py tests/test_policy_executor.py

# 显式启用真实 Docker 集成测试；不访问 LLM / GitHub，也不推送代码。
$env:MAS_DOCKER_TESTS = '1'
./.venv/Scripts/python.exe -m pytest -q tests/test_docker_integration.py
Remove-Item Env:MAS_DOCKER_TESTS
```

Linux 对应使用 `.venv/bin/python`，并以 `MAS_DOCKER_TESTS=1 .venv/bin/python -m pytest -q tests/test_docker_integration.py` 启用真实容器验证。

## 独立接入

```python
from mas.core import AgentRuntime

with AgentRuntime("coder") as rt:
    rt.workspace.write_text("main.py", "print('hello')\n")
    result = rt.executor.run_argv(["python", "main.py"], timeout=10)
    assert result.ok, result.stderr
    print(result.stdout)
```

- coder 默认使用 Docker，镜像不存在 / 引擎不可用就报错，不自动执行宿主机命令。镜像不会在任务运行时自动下载或构建。
- 每个执行器实例有唯一容器名，只挂载自己的工作区；容器用 `sandbox` 用户，移除 capabilities，禁止新增权限，限制 CPU、内存和进程数。网络遵循现有 `network` 配置，coder 当前允许联网。
- `run_argv` 直接传参数数组，不经 shell 展开；`run` 在容器内使用 Bash。Python / pytest / Git 的参数优先走 `run_argv`。
- 普通执行不携带宿主机 API key 或 GitHub Token。旧配置中的 `secrets` 不会恢复凭据注入；后续已补的专用 GitHub 推送通道使用独立凭据容器，不改变普通执行器行为。
- 命令超时会强制删除整个容器，包括其后台进程；下一次执行重建容器。工作区文件保留，临时安装在容器系统中的依赖会丢失，应预装到镜像。超时返回的 stdout 暂为空，不保证保留部分输出。
- 使用 `with` 或 `rt.close()` 显式清理；进程正常退出另有 atexit 清理。被强制终止、Docker daemon 不可达时不能保证自动回收，删除失败会明确报错并保留引用用于重试。
- `backend="local"`（兼容 `prefer_docker=False`）是可信本地调试开关，不是沙箱；不得用它代替真实容器验证。所有需要执行环境的 agent 现在均默认使用 Docker。
- 不直接开放连接容器的 CAMEL TerminalToolkit，避免工具绕过本执行器的审批 / 超时路径。

## 复用来源与边界

容器的惰性初始化、`exec_run(..., demux=True)` 与显式清理结构参考现有依赖 [CAMEL v0.2.90 DockerInterpreter](https://github.com/camel-ai/camel/blob/v0.2.90/camel/interpreters/docker_interpreter.py)，按 [Docker SDK containers 接口](https://docker-py.readthedocs.io/en/stable/containers.html) 实现。没有另建调度或记忆框架。

此处容器隔离并不将 Policy 的命令正则变成完整权限系统。GitHub 推送审批 / 凭据、Agent 3 客观成功判定和显式交接现已实现，当前边界见 [AGENT3.md](AGENT3.md)；跨 agent 自动交接与产物复制仍待调用方接入。以下验证结果保留前置修复阶段的历史状态，本次容器与模型结果见 [2026-11-15 最新实测](evidence/agent3-20261115-docker/README.md)。

## 历史验证结果（2026-11-03）

- 已在本机启动 Docker Linux 引擎并成功构建 `maie5221-mas-sandbox:latest`。
- 首轮执行器相关离线测试为 29 passed、1 skipped；随后增加 Git 审批只触发一次的回归用例，并纳入全量回归。
- 最终全量回归：51 passed、1 failed、1 skipped。唯一失败是原有的 `test_symlink_escape_blocked`，Windows 账户无符号链接创建权限（WinError 1314），尚未执行到越界断言；没有修改系统权限或关闭该测试。
- 单独显式启用的真实 Docker 集成测试：1 passed。验证工作区文件读写、无法读取相邻 filer 目录、三类凭据不注入、非零退出码、超时销毁后台进程和重建后保留工作区文件。
- API key 保持为空，没有调用 LLM、提交或推送 GitHub。全量回归在沙箱外执行，以避免本机沙箱对 CAMEL 异步测试 / 文件操作的限制；Docker 测试通过已批准的本机引擎访问运行。
