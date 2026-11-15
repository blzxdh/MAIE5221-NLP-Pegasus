# Agent 3 基线记录（2026-11-11）

运行平台：Windows PowerShell、Python 3.11.5、CAMEL 0.2.90；代码执行与固定评测在 Docker Linux 中。

## HKGAI 实测

模型 `t2_hkgai-v3_fp8_1m_e7`，temperature=0.2，客户端 timeout=60s，max_retries=0；每项最多 3 个反馈轮次、8 次模型迭代、40 次工具调用、4 次测试运行。关闭自动反思和聊天持久化，独立新工作区。

| 用例 | 符合预期 | 反馈轮次 | 修复轮次 | 测试重跑 | 总耗时/s | 失败类型 |
|---|---|---:|---:|---:|---:|---|
| repair | 否 | 1 | 0 | 0 | 31.125 | model_api |
| new_module | 否 | 1 | 0 | 0 | 25.813 | model_api |
| git_only | 否 | 1 | 0 | 0 | 23.203 | model_api |
| missing_input | 否 | 1 | 0 | 0 | 22.141 | model_api |

**端到端通过率：0/4（0%）。四项均为 APITimeoutError，模型工具调用数为 0；修复轮次为 0 表示尚未进入修复，不代表一次解决。当前样本无法估计模型能力。**

独立诊断：对配置网关 api1.hkgai.net:443 的 TCP 连接在 5 秒超时；带认证的 /models 连通检查在约 16 秒报 URLError，没有输出密钥或响应正文。超时字段是传给 SDK 的配置，不是整项任务的总时间上限。实际超时由底层连接路径控制，表中耗时按墙钟计。

复现：`.\.venv\Scripts\python.exe -X utf8 scripts/evaluate_coder.py --output data/agent3-hkgai-rerun`。待网关连通后使用新输出目录重跑，不能将本轮 0% 解读为任务推理失败。

原始脱敏结果：[hkgai.json](hkgai.json)。记录精确源码哈希；运行后又修正了取消停点和评测分类，当前代码见主仓库，不能将运行时哈希当作最终工作树版本。

## 脚本模型工程验证

| 用例 | 符合预期 | 总耗时/s | 测试重跑 |
|---|---|---:|---:|
| repair | 是 | 10.562 | 1 |
| new_module | 是 | 4.563 | 0 |
| git_only | 是 | 3.531 | 0 |
| missing_input | 是 | 0.609 | 0 |

**通过率 4/4（100%），仅用于证明真实 CAMEL → 工具 → Docker / Git / 外部验收链路。不能作为 HKGAI 能力数据。** repair 的固定测试修复前失败、修复后通过，评测测试 SHA-256 未改变。

复现：`.\.venv\Scripts\python.exe -X utf8 scripts/evaluate_coder.py --provider scripted --output data/agent3-scripted-rerun`。

原始脱敏结果：[scripted.json](scripted.json)。本地 data 下另有工作区、JUnit、任务记录；data 不提交。

## 验证范围

- Agent 3 专项命令：`python -X utf8 -m pytest -q tests/test_coder_agent.py tests/test_coder_tools.py tests/test_git_transport.py tests/test_coder_lifecycle.py tests/test_coder_planner.py tests/test_coder_acceptance.py` → **62 passed in 55.89s**，包含 CAMEL 包装的模型错误分类、交接后仅一次模型调用、取消收尾异常、禁止反思、排队取消与续跑。
- Docker：`$env:MAS_DOCKER_TESTS="1"; python -X utf8 -m pytest -q tests/test_coder_docker.py tests/test_docker_integration.py` → **5 passed**。已构建最新仓库要求的 Agent 2 镜像；首次缺镜像的失败在构建后消除。
- 最终全量：`python -X utf8 -m pytest -q` → **521 passed, 5 failed, 11 skipped, 287 subtests passed in 71.07s**。完整日志在本地 `data/agent3-full-final.log`。其中 3 项为 Windows 符号链接权限 WinError 1314，1 项为 Docker Unix 路径分隔符预期，1 项为 Filer 并发写入。后两项单独复现仍失败；未修改这些组件，也未跳过或削弱它们。
- GitHub 外部推送按用户要求延期；本地真实 bare remote 与模拟凭据故障的证据不能替代真实 GitHub 认证。
