# Agent 3 交付复核（2026-11-15）

本页保留 Docker 启动前的初次复核。后续已运行真实 Docker / HKGAI 并处理五项原失败，当前结果见[后续实测](../agent3-20261115-docker/README.md)。

Windows PowerShell，仓库根目录，项目 `.venv` Python。`git fetch origin`、`git pull --ff-only origin main` 成功，main 仍为 `8103e93`。工作保留在 `codex/agent3-acceptance-lifecycle`，按最新要求只提交本地，不推送、不创建或合并 PR。

## 本次改动与复核

- 汇总现有固定验收、Planner 显式续跑、取消与交接停点工作；更新 Agent 3 说明、开发计划、验收/沙箱文档，以及 README 的 Agent 3 段落和公共接口中的 Coder 小节。
- 独立代码复核发现 Git-only/缺少输入验收仅检查顶层 `.py`，会遗漏 `src/client.py`。新增两项真实脚本模型回归，修正前两项均失败；修正为复用工作区快照递归检查（排除内部目录），专项回归通过。
- Searcher、Filer、公共执行器、公共记忆、群聊路由及其测试保持原样。Planner 只新增桥接器导出。
- `git diff --check` 通过；更新文档的本地 Markdown 文件链接检查无缺失，证据 JSON 均可解析，待提交文件未发现本机 `.env` 中凭据或常见 GitHub Token 格式。`python -X utf8 scripts/evaluate_coder.py --help` 与 `python -X utf8 -m mas.main coder --help` 均退出 0（使用项目 `.venv` Python）。

## 实际验证命令与结果

下列 pytest 命令在本机沙箱外 PowerShell 执行；沙箱内完整运行停在早期线程用例，已中断，不作为通过证据。

```powershell
# 修正前，预期失败：2 failed、12 deselected。
.\.venv\Scripts\python.exe -X utf8 -m pytest -q tests/test_coder_acceptance.py -k reject_nested

# 修正后，64 passed in 37.26s。
.\.venv\Scripts\python.exe -X utf8 -m pytest -q tests/test_coder_tools.py tests/test_coder_agent.py tests/test_git_transport.py tests/test_coder_acceptance.py tests/test_coder_lifecycle.py tests/test_coder_planner.py

# 最终完整回归，523 passed、5 failed、11 skipped、287 subtests passed in 53.33s。
.\.venv\Scripts\python.exe -X utf8 -m pytest -q
```

完整测试没有全绿。五项失败与基线核对如下：

| 用例 | 原因/现象 | 未修改 main 核对 |
|---|---|---|
| `tests/test_docker_executor.py::test_desktop_socket_selected_without_default_socket` | Windows 路径分隔符与 Unix socket 字符串预期不一致 | 复现失败 |
| `tests/test_search_sandbox.py::test_input_directory_symlink_cannot_touch_sibling` | 创建符号链接时报 WinError 1314 | 复现失败 |
| `tests/test_search_sandbox.py::test_worker_rejects_request_file_symlink` | 创建符号链接时报 WinError 1314 | 复现失败 |
| `tests/test_workspace.py::test_symlink_escape_blocked` | 创建符号链接时报 WinError 1314 | 复现失败 |
| `tests/test_file_tools.py::test_atomic_writes_use_independent_temporary_files` | 并发写入结果含 ERROR，间歇失败；本次未定位其内部根因 | 单跑先通过，重复运行第 2 次复现同一断言失败 |

基线通过 `git archive --format=zip --output=data/agent3-main-baseline-20261115.zip HEAD` 导出未修改的 `8103e93`，展开到被忽略的 `data/agent3-main-baseline-20261115/`；在该目录用项目 Python 对上述完整 node ID 运行 pytest，加载归档内 src。前四项合跑为 4 failed；Filer 用例单独复测最多五次，第二次失败后停止。没有跳过、削弱测试或修改系统权限。

本地日志（不提交）：

- `data/agent3-review-20261115-focused.log`
- `data/agent3-review-20261115-final.log`
- `data/agent3-review-20261115-baseline.log`
- `data/agent3-review-20261115-filer-baseline-repeat.log`

## 未验证项

`docker version --format '{{.Server.Version}}'` 无法连接 `dockerDesktopLinuxEngine`；`docker desktop start` 报 Docker Desktop 注册项不存在，常规安装路径也不存在。故本次未重跑真实 Docker 集成、Docker 脚本评测或 HKGAI 固定验收；未安装或改动系统环境。

2026-11-11 的 Docker 5 passed、脚本评测 4/4、HKGAI 超时 0/4 为[历史证据](../agent3-20261111/README.md)，不能当作本次最终代码的实测结果。真实 GitHub 工具推送仍待专用测试仓库与凭据，本次本地 Git 提交不构成该工具的验收。
