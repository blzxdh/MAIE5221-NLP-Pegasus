# Agent 3 Docker / HKGAI 实测（2026-11-15）

本页记录用户启动 Docker 后的后续验证，取代[初次复核](../agent3-20261115/README.md)中的当前环境状态。分支 `codex/agent3-acceptance-lifecycle`，评测基于 `1043526`，报告另含源码与未提交 diff 哈希。依照用户要求保留本地提交，不推送。

## 真实 Docker 与模型验收

宿主：Windows PowerShell、项目 `.venv` Python 3.11；Docker Engine 29.7.2，现有 `maie5221-mas-sandbox:latest` 与 `maie5221-agent2-sandbox:latest`。测试代码在容器内执行，模型 API 调用来自宿主机。

```powershell
$env:MAS_DOCKER_TESTS='1'
.\.venv\Scripts\python.exe -X utf8 -m pytest -q tests/test_coder_docker.py tests/test_docker_integration.py
Remove-Item Env:MAS_DOCKER_TESTS

.\.venv\Scripts\python.exe -X utf8 scripts/evaluate_coder.py --provider scripted --output data/agent3-docker-scripted-20261115
.\.venv\Scripts\python.exe -X utf8 scripts/evaluate_coder.py --provider hkgai --output data/agent3-hkgai-20261115
```

- 真实 Docker 集成：**5 passed in 16.86s**，包含工具修复提交闭环、只读 Git bundle、工作区/凭据/网络隔离、超时销毁与清理；没有外部 GitHub 推送。
- 脚本模型四类固定验收：**4/4**，用于工程链路验证。
- 用户明确授权课程 HKGAI 四类任务输入和执行反馈传输后，真实 HKGAI 固定验收：**4/4**。模型 `t2_hkgai-v3_fp8_1m_e7`，temperature 0.2，timeout 60s，SDK retries 0，每项最多 3 个反馈轮次，关闭自动反思。

| 用例 | HKGAI 状态 | 总耗时/s | 反馈轮次 | 测试重跑 | 脚本总耗时/s |
|---|---|---:|---:|---:|---:|
| repair | completed | 14.437 | 1 | 0 | 6.781 |
| new_module | completed | 8.625 | 1 | 0 | 3.094 |
| git_only | completed | 18.375 | 1 | 0 | 2.641 |
| missing_input | needs_input | 6.515 | 1 | 0 | 0.500 |

两个 provider 的修复前固定评测均失败、修复后均通过，测试 SHA-256 保持一致。HKGAI 一次修改后即通过；脚本模型刻意先跑公开失败测试再修改，故脚本 repair 有一次测试重跑。missing_input 是正确请求输入，`success=false`，不能计为代码任务完成，但符合此验收用例预期。单次四类小任务不代表总体能力，也未完成跨成员在线联调。

脱敏报告：[hkgai.json](hkgai.json)、[scripted.json](scripted.json)。历史 API 超时 0/4 保留在 [2026-11-11 基线](../agent3-20261111/README.md)，不覆盖原始记录。

## 五项原失败的诊断与处理

| 原失败 | 诊断 | 处理 |
|---|---|---|
| `test_workspace.py::test_symlink_escape_blocked` | Windows 创建符号链接时报 WinError 1314，尚未运行到安全断言 | 公共测试 fixture 只对实际 1314 明确 skip；原越界断言保留 |
| `test_search_sandbox.py::test_input_directory_symlink_cannot_touch_sibling` | 同上 | 同上；仍检查 worker 未执行、相邻文件未被修改 |
| `test_search_sandbox.py::test_worker_rejects_request_file_symlink` | 同上 | 同上；仍检查实际 worker 拒绝链接输入 |
| `test_docker_executor.py::test_desktop_socket_selected_without_default_socket` | 预期字符串混合 Windows 和 Unix 分隔符 | 仅修正测试通过 pathlib 构造预期路径，生产逻辑不变 |
| `test_file_tools.py::test_atomic_writes_use_independent_temporary_files` | 真实并发替换复现 WinError 5，另一线程替换成功；是实际写入可用性问题 | Filer 仅对 WinError 5/32/33 最多尝试 3 次，间隔 10ms/20ms。其他错误立即失败；永久拒绝仍返回 ERROR 并清理临时文件，不取消原子写入 |

新增 3 个暂时拒绝与 1 个永久拒绝回归，修正前 **4 failed**，修正后通过，检查最终正文、备份、重试上限与临时文件清理。原并发测试仍强制两个线程首次同时替换，只让后续重试绕过该一次性 barrier；真实并发用例重复 **10/10 passed**。

不是将五项一律忽略：实际写入错误已修复，路径测试已修正；创建权限不足的安全用例明确标记未执行，不宣称 Windows 上已经验收。

## Linux 符号链接边界验证

使用现有 Agent2 Linux 镜像执行[可复现检查脚本](linux_symlink_check.py)，真实创建符号链接，调用当前生产 `Workspace`、`SandboxSearchBackend` 与 `worker._request_file`：**3 tests OK，0 skipped**。覆盖工作区链接越界拒绝、检索请求目录链接不执行 worker 且不改变相邻文件、worker 拒绝链接请求文件。

该脚本为针对边界的检查：用简单 runtime 适配对象和 LocalExecutor 在 Linux 容器内触发真实 IPC 路径检查；executor 的运行入口替换为失败哨兵，确认链接被拒绝前不会执行 worker。没有启动模型或嵌套 Docker，也不是在 Linux 重跑整个 pytest 套件。容器断网、只读挂载源码，不携带 `.env` 或凭据。

```powershell
$sourceDir = (Resolve-Path 'src').Path
$agent2Dir = (Resolve-Path 'agent2_day1_day2').Path
$verificationScript = (Resolve-Path 'docs/evidence/agent3-20261115-docker/linux_symlink_check.py').Path
docker run --rm --network none `
  --mount "type=bind,source=$sourceDir,target=/source/src,readonly" `
  --mount "type=bind,source=$agent2Dir,target=/source/agent2_day1_day2,readonly" `
  --mount "type=bind,source=$verificationScript,target=/checks/linux_symlink_check.py,readonly" `
  --env 'PYTHONPATH=/source/src:/source/agent2_day1_day2' `
  --env 'PYTHONDONTWRITEBYTECODE=1' `
  --entrypoint python maie5221-agent2-sandbox:latest /checks/linux_symlink_check.py
```

原计划构建完整 Linux 测试镜像，但下载模型相关依赖耗时较长，已中断该构建并改用现有镜像完成上述定向验证；不声称完整 Linux 回归通过。日志：`data/agent3-linux-symlinks-20261115.log`。

## 最终 Windows 回归

```powershell
$env:MAS_DOCKER_TESTS='1'
.\.venv\Scripts\python.exe -X utf8 -m pytest -q
Remove-Item Env:MAS_DOCKER_TESTS
```

**535 passed、8 skipped、287 subtests passed in 68.31s，0 failed。** 跳过项包含 Windows 无创建权限的符号链接用例和既有 POSIX-only 用例，不能当作安全断言已在 Windows 执行。受影响四模块先行回归为 **81 passed、5 skipped in 5.49s**（该先行命令未开启 Docker opt-in）。

日志保存在忽略目录 `data/agent3-docker-20261115.log`、`data/agent3-full-docker-final-20261115.log`、`data/agent3-portability-fix-20261115.log` 和 `data/agent3-concurrent-repeat-20261115.log`。真实 GitHub 工具推送仍未验证。

收尾独立复核未发现重要问题。`git diff --check`、更新文档的本地 Markdown 链接、证据 JSON 解析均通过；待提交内容未匹配本机 `.env` 的凭据值或常见 GitHub Token 格式。
