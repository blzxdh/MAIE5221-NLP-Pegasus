# Agent 4（Filer）

负责人：C    类别：[改CAMEL] / [自研]

`FilerAgent` 继承 `MasAgent`，`step()` / `astep()` 会自动完成"检索经验 → 调用模型 → 记录 episode"，因此工具层不写记忆、不写日志文件。

> Agent 2（Searcher）由独立检索实现负责（`agent2_day1_day2/` 包，见 [AGENT2.md](AGENT2.md)），本文档只覆盖 Agent 4。

## 负责范围

| 文件 | 内容 |
|---|---|
| `src/mas/tools/file_tools.py` | `read_file` / `write_file` / `edit_file` / `delete_file` / `list_files` |
| `src/mas/agents/filer.py` | Filer 提示词、`FilerAgent.judge_success`、`build_filer` |
| `src/mas/main.py` | `mas filer` 独立入口（`cmd_filer`） |
| `tests/test_file_tools.py`、`tests/test_filer_agent.py`、`tests/test_filer_cli.py` | 离线测试 |
| `docs/AGENT4.md` | 本文档 |

## 工具接口

工具不抛异常：文件工具返回字符串，失败时返回 `"ERROR: ..."`，让模型能读懂并自行决定下一步。

```python
read_file(path, max_chars=4000) -> str    # 超过 max_chars 截断并标注全文长度；max_chars=0 读全文
write_file(path, content) -> str          # 覆盖前备份到 .backup/；临时文件 + os.replace 原子写入
edit_file(path, old, new) -> str          # old 必须恰好出现一次；修改前备份；原子写入
delete_file(path) -> str                  # rt.policy.check(Action(..., "file_delete", path)) 先审批
list_files(path=".", recursive=False) -> list[str]   # 目录以 / 结尾；recursive=True 递归列出；.backup/ 不列出
make_dir(path) -> str                     # 创建目录（可多级）；.backup/ 下不允许
delete_dir(path) -> str                   # 删除空目录，需要人类批准；非空目录拒绝
```

- 后缀白名单来自 `config.ALLOWED_DOC_SUFFIXES`（`.md` / `.txt`），只作用于文件；目录名不受后缀限制。
- 所有路径经 `Workspace.resolve()`，拒绝绝对路径、`../` 和符号链接逃逸；递归列举会跳过工作区内的符号链接。
- 单文档上限 `MAX_DOC_BYTES = 1_000_000` 字节。
- 读文件默认最多返回 `DEFAULT_READ_CHARS = 4000` 字符：1 MB 文档约 25 万 token，整份塞进上下文会直接挤爆窗口。截断时在末尾标注全文长度，需要全文时显式传 `max_chars=0`。
- `.backup/` 是保留目录，各平台统一按大小写折叠后的名称保护。`write_file` / `edit_file` / `delete_file` / `make_dir` / `delete_dir` 拒绝 `.backup/`、`.BACKUP/` 等路径，也会检查解析后的符号链接目标。`read_file` 可读回备份。
- 目录操作：`make_dir` 可一次建多级目录，已存在时返回提示而不是报错；`delete_dir` 只删除空目录，非空目录、工作区根目录和普通文件都会被拒绝，审批通过后才真正删除。
- 正文和备份都先写入同目录中独占创建的随机临时文件，再通过 `os.replace` 替换目标。并发写入使用各自的临时文件。写入或替换发生异常时清理本次临时文件，原目标保留。
- Windows 并发替换若返回 WinError 5/32/33，最多尝试 3 次，间隔 10ms、20ms；其他错误立即返回失败，持续拒绝也会返回 ERROR，保留原文件和已有备份。原子替换不提供多操作事务或并发编辑合并。
- 错误字符串把宿主机绝对路径换成相对路径（`ERROR: 文件不存在：notes/a.md`），不把本机目录结构喂给模型。
- 备份目录结构与被备份文件一致：`notes/a.md` → `.backup/notes/a.md`，同名文件只保留最近一次备份，可用 `read_file(".backup/notes/a.md")` 读回。
- 删除是危险操作：没有 `approval_fn` 时 `Policy` 默认拒绝，文件保持原样。
- `Workspace.list_dir()` 在 Windows 上返回反斜杠，`list_files` 统一转成正斜杠再交给模型。

## 成败判定（不只凭模型自称）

`FilerAgent.judge_success` 先取基类结论：异常、没有完整响应、任一工具返回 `ERROR:`（`ToolResult.ok is False`）都直接判失败；基类在缺少 `result_validator` 时返回 `None`（未验证），filer 再按自己的规则给结论。

默认验收检查以下失败条件。

- 回答里出现 `ERROR:`；
- 回答声称"已创建 / 已写入 / 已删除…"，但本轮没有调用 `write_file` / `edit_file` / `delete_file` / `make_dir` / `delete_dir`；
- 任务要求改动文件时，需要 `write_file` / `edit_file` / `delete_file` 的证据。只调用目录工具无法通过文件验收。单独的目录变更任务需要 `make_dir` / `delete_dir` 的证据。

缺少实际文件工具调用、且无法确定任务是否要求变更时，结果记录为 `unverified`。该状态进入 Workforce 后会触发失败处理，经历统计会单独计数。读取和列目录同样需要文件工具证据。可传入公共基类的 `result_validator`，检查任务要求的目标路径、内容等业务条件。

工具证据通过 `MasAgent.tool_results()` 从 CAMEL 的 `tool_calls` 提取，兼容 dict 与 `ToolCallingRecord`。默认验收覆盖工具执行证据，具体内容要求由业务验收函数检查。

## 独立运行

不经过 Planner，直接跑 Agent 4（默认 Docker；本地调试可加 `--backend local`）：

```powershell
$env:PYTHONUTF8=1
.\.venv\Scripts\python.exe -X utf8 -m mas.main filer "创建 notes/demo.md，内容为：第一条。"
.\.venv\Scripts\python.exe -X utf8 -m mas.main filer "删除 notes/demo.md"     # 会先请求人类批准
```

- 输出是 JSON：`success` / `status` / `error` / `content` / `tools`；`success` 不是 `true` 时退出码为 1。
- 删除会打印 `[审批] filer 请求执行 file_delete：notes/demo.md`，输入 `y` 才执行。
- 跨 agent 演示仍然用 `mas run "……"`，那条路径走 Workforce + Planner。

## 沙箱与隔离

Filer 只读写自己的 `data/workspaces/filer/`，`configs/agents.yaml` 里保持 `needs_sandbox: true`：与其他需要执行环境的 agent 一样，CLI 会为它准备独立容器并只挂载自己的工作区；文件工具通过挂载的同一工作区读写，`Workspace.resolve()` 负责路径边界，`Policy` 负责删除审批。filer 本身不执行命令，容器主要是与团队其他 agent 一致的隔离边界。

## Workforce 下的工具调用

`camel` 的 `SingleAgentWorker` 会把每个子任务包装成「You must return a valid JSON object… ONLY the JSON object」。HKGAI v3 会照做，于是**完全不调用工具**，只输出内容或一句"文件已创建"。对照实验：

- 同样的任务直接交给 agent（`agent.step(...)`）：工具调用正常，文件真的写入；
- 经过 Workforce：模型直接作答，`response.info["tool_calls"]` 为空。

处理方式：在 filer 的 `_before()` 里，给送入模型的消息末尾追加一条执行要求 `NUDGE`（必须调用文件工具，只输出文字不算完成）。这不改动其他成员的模块，只是约束自己 agent 收到的输入。

实测（Coordinator 提示词保持原样）：加 `NUDGE` 前 s-001 为 0/3，加之后 3/3。

2026-11-18 复核：Planner 提示词更新（`b8937f2`）后，把 `NUDGE` 置空连跑 4 个纯文件 Workforce 任务，全部成功（见下方 e2e 记录）。NUDGE 对纯文件任务已不是必需；是否删除等待 s-001 在关闭 NUDGE 的情况下跑通一次再定。

## 与旧原型的差异

旧目录 `project/agents/agent4` 是独立 ChatAgent + 自写 `JsonlLogger`。移植到模板后：

| 旧写法 | 现在 |
|---|---|
| 自己 `build_model()` / 自己建 ChatAgent | `build_filer(rt, model)`，模型统一 `create_model()` |
| 自写 `memory.jsonl` 日志 | 删除，`MasAgent` 自动 recall / `finish_episode` |
| 工具返回 dict | 文件工具返回字符串（模板约定） |
| `confirm=True` 参数 | `Policy.check()` + HITL `approval_fn` |
| 自己写路径检查 | `Workspace.resolve()` |
| 无备份 | 覆盖 / 编辑 / 删除前备份到 `.backup/` |

## 本地验证

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m pytest tests/test_file_tools.py tests/test_filer_agent.py tests/test_filer_cli.py -q
```

测试全部离线：文件操作使用 `tmp_path` 工作区，agent 用 CAMEL `StubModel`，CLI 用假 runtime / 假 agent。不需要 API key、网络或 Docker。

## 端到端验证记录

### 2026-11-19（目录操作验收修复，Docker + DeepSeek Flash）

- 实际创建目录和文档，核对文件内容。空目录在批准后删除。首次递归列目录时，模型直接复述了先前列出的内容，记为 `unverified`。在新会话中确认调用 `list_files(recursive=true)` 并返回嵌套文件路径。
- 群聊 s-001 中，DuckDuckGo 返回错误，Brave 限流，Yahoo 取得检索结果。Searcher 和 Filer 子任务均为 `DONE`，实际生成了含多条 Python 3.13 新特性和来源链接的 `notes/py313.md`。

### 2026-11-18（Agent 2 修复后复测 + NUDGE 复核）

- **群聊 s-001（检索 + 写文件）仍未跑通**：`mas chat` 群聊把任务交给 planner，searcher 两轮都返回
  `HTTP_ERROR: Search provider returned HTTP 202.`（`backend=duckduckgo`），
  Workforce 在调用 filer 之前终止。该次记录未观察到备用引擎的尝试。当前主分支的默认检索已配置备用引擎。
  群聊里的 filer 纯文件任务已在 2026-11-16 验证成功。
- **NUDGE 复核**：Planner 提示词已在 `b8937f2` 更新。把 `filer.NUDGE` 置空后，用 Workforce 连跑 4 个
  纯文件任务（创建、列表、会议纪要整理等）：4/4 `TaskState.DONE`、quality 95，文件都真实写入并用
  `read_file` 核对，filer episode 全部 `succeeded`。说明在新提示词 + HKGAI v3 下，NUDGE 对纯文件任务
  已不是必需；由于 s-001 仍被 Agent 2 阻断，建议保留 NUDGE，等 s-001 在关闭 NUDGE 时跑通一次再删。

### 2026-11-16（main 最新复验）

| # | 命令 | 结果 |
|---|---|---|
| 1 | `mas filer "创建 notes/agent4_postmerge.md…"` | success=true；`write_file` + `read_file`，内容核对一致 |
| 2 | `mas run "把这句话写入 notes/task_identity.md…"` | filer 收到 `task_id=t-432c3358.1`、`parent_id=t-432c3358`，episode 记录同一组身份；`TaskState.DONE`，quality 95 |
| 3 | `mas run` s-001（检索 + 写文件） | ❌ 仍未通过：searcher 返回 `INVALID_REQUEST: query must be a non-empty string of at most 500 characters.`，Workforce 在 filer 之前终止。任务身份传播后 Agent 2 无法从 Workforce 包装文本里解析 query，仍属 Agent 2 侧问题 |

`3f00b8d fix(planner): propagate worker task and parent identities` 之后，Workforce 派给 filer 的子任务会把 `task_id` / `parent_id` 写进 episode，之前"跨 agent 无法关联"的限制已消除。

### 2026-11-09（合并进 main 后复验，Docker + HKGAI `t2_hkgai-v3_fp8_1m_e7`）

镜像：`maie5221-mas-sandbox:latest`（filer 使用）、`maie5221-agent2-sandbox:latest`（searcher 使用）。

| # | 命令 | 结果 |
|---|---|---|
| 1 | `mas filer "创建 notes/agent4_cli.md…"` | success=true；`write_file` + `read_file`，文件 17 B |
| 2 | `mas filer "把内容改成：第二版内容"` | success=true；`edit_file` + `read_file`；`.backup/notes/agent4_cli.md` 保留旧版 28 B |
| 3 | `mas filer "删除 notes/agent4_cli.md"`（stdin 输入 `y`） | 先打印 `[审批] filer 请求执行 file_delete：notes/agent4_cli.md`；批准后 `delete_file` + `list_files`，文件消失、备份保留 17 B |
| 4 | `mas run "把这句话写入 notes/workforce_demo.md…"` | Planner 直接派给 filer；`notes/workforce_demo.md`（42 B）生成，`TaskState.DONE`，quality score 95 |
| 5 | `mas run` s-001（检索 + 写文件） | ❌ 未通过：searcher 返回 `HTTP_ERROR`，重试时模型调用报 `RuntimeError: Event loop is closed`，Workforce 在 filer 执行前终止。与 Agent 4 无关，属 Agent 2 / 网络侧问题 |

说明：独立入口输出里的 `tools[].ok` 为 `null`，是因为文件工具按模板约定返回字符串，`ToolResult` 无法从中提取机器可验证的成功标志；filer 的成败由"调用了哪个工具 + 回答是否自相矛盾"判定（见上一节）。

### 2026-11-05 / 06（旧版 searcher 时期）

HKGAI `t2_hkgai-v3_fp8_1m_e7`；当时 searcher 还是旧实现，已由独立检索包取代，仅作历史记录。

用 `eval_tasks/sample_tasks.jsonl` 的 s-001 跑 `mas run`：

| # | 结果 | 现象 / 处理 |
|---|---|---|
| 1 | 失败 | `.env` 缺配置，模型调用 401 |
| 2 | 成功 | searcher 调 `web_search` + 3 次 `fetch_page`；filer 调 `write_file` / `list_files` / `read_file`，`notes/py313.md` 生成（5827 字节、17 条来源） |
| 3 | 失败 | filer 只回"文件已创建"，实际没写；当时 judge 只看文本，误记成功 → 加工具证据规则 |
| 4 | 失败 | 两个 agent 都没调工具，被新规则判失败（不再假成功） |
| 5 | 0/3 | 只有证据规则、没有 `NUDGE` 时，模型仍然不调工具 |
| 6 | **3/3** | 加上 `NUDGE` 后，Coordinator 提示词不变，每轮都调用工具，`notes/py313.md` 均生成（22–33 条来源） |

Windows 上跑 CLI 需要 UTF-8 模式，否则 Workforce 打印含 `⚠` 等字符时会被 GBK 编码卡死：

```powershell
$env:PYTHONUTF8=1
.\.venv\Scripts\python.exe -X utf8 -m mas.main run "……"
```

## 已知限制

- `list_files` 默认只列一层，需要递归时显式传 `recursive=true`；`.backup/` 不出现在列表里，只能用已知路径 `read_file` 读回。
- `read_file` 默认只返回前 4000 字符，长文档需要显式传 `max_chars=0` 才能读全文。
- `delete_dir` 只删除空目录，不支持递归删除；目录改名 / 移动也没有单独工具（可以 read_file + write_file + delete_file 组合完成）。
- 成败判定依赖 CAMEL 的 `response.info["tool_calls"]`；如果上层替换了 ChatAgent 的实现，需要同步调整。
- `NUDGE` 是针对当前模型行为的工程手段，不是通用解法；2026-11-18 实测新 Planner 提示词下纯文件任务已不需要它，是否删除等 s-001 复测。
- Coordinator 的子任务措辞会放大"直接作答"的倾向；如果 B 后续调整 `orchestration/prompts.py`，建议重跑 s-001 观察是否还有必要保留 `NUDGE`。
- s-001 依赖检索先取得可读来源。历史失败包括 2026-11-09 的 `HTTP_ERROR` 和 `Event loop is closed`、2026-11-16 的 `INVALID_REQUEST`，以及 2026-11-18 的 DuckDuckGo HTTP 202。要复核跨 Agent 流程，请确认检索容器与待测提交一致。
