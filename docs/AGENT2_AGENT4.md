# Agent 2（Searcher）与 Agent 4（Filer）

负责人：C    类别：[改CAMEL] / [自研]

两个 agent 都继承 `MasAgent`，也就是说 `step()` / `astep()` 会自动完成"检索经验 → 调用模型 → 记录 episode"，因此工具层不写记忆、不写日志文件。

## 负责范围

| 文件 | 内容 |
|---|---|
| `src/mas/tools/search_tools.py` | `web_search` / `fetch_page` |
| `src/mas/tools/file_tools.py` | `read_file` / `write_file` / `edit_file` / `delete_file` / `list_files` |
| `src/mas/agents/searcher.py` | Searcher 提示词、`SearcherAgent.judge_success`、`build_searcher` |
| `src/mas/agents/filer.py` | Filer 提示词、`FilerAgent.judge_success`、`build_filer` |
| `tests/test_search_tools.py`、`tests/test_file_tools.py`、`tests/test_searcher_filer_agents.py` | 离线测试 |
| `docs/AGENT2_AGENT4.md` | 本文档 |

除 `pyproject.toml` 增加 `requests` 依赖外，不改动其他成员负责的模块。

## 工具接口

工具都不抛异常：文件工具返回字符串，搜索工具返回结构化列表，失败时分别返回 `"ERROR: ..."` 或 `[{"error": "..."}]`，让模型能读懂并自行决定下一步。

### SearchTools

```python
web_search(query: str, k: int = 5) -> list[dict]
# -> [{"title", "url", "snippet"}, ...]；失败 -> [{"error": "..."}]
# 按 URL 去重，k 限制在 1–10，snippet 截断到 300 字符

fetch_page(url: str, max_chars: int = 4000) -> str
# -> 正文文本（超长时截断并标注全文长度）；失败 -> "ERROR: ..."
# 只接受 http / https；去掉 script / style / nav / footer 等噪音，优先 <article> / <main>
```

`web_search` 把 CAMEL `SearchToolkit.search_duckduckgo()` 的原始字段（`result_id` / `description`）统一成 `{title, url, snippet}`，同时兼容 ddgs 的 `href` / `body` 字段。

`fetch_page` 用 `resp.content` 而不是 `resp.text` 解析：没有 `charset` 的 `text/html` 响应会被 requests 猜成 ISO-8859-1，直接按 UTF-8 严格解码再交给 BeautifulSoup，中文页面才不会变成乱码（`tests/test_search_tools.py` 里有对应回归用例）。

### DocFileTools

```python
read_file(path, max_chars=4000) -> str    # 超过 max_chars 截断并标注全文长度；max_chars=0 读全文
write_file(path, content) -> str          # 覆盖前备份到 .backup/；临时文件 + os.replace 原子写入
edit_file(path, old, new) -> str          # old 必须恰好出现一次；修改前备份；原子写入
delete_file(path) -> str                  # rt.policy.check(Action(..., "file_delete", path)) 先审批
list_files(path=".") -> list[str]         # 目录以 / 结尾；.backup/ 不列出
```

- 后缀白名单来自 `config.ALLOWED_DOC_SUFFIXES`（`.md` / `.txt`）。
- 所有路径经 `Workspace.resolve()`，拒绝绝对路径、`../` 和符号链接逃逸。
- 单文档上限 `MAX_DOC_BYTES = 1_000_000` 字节。
- 读文件默认最多返回 `DEFAULT_READ_CHARS = 4000` 字符：1 MB 文档约 25 万 token，整份塞进上下文会直接挤爆窗口。截断时在末尾标注全文长度，需要全文时显式传 `max_chars=0`。
- `.backup/` 只读：`write_file` / `edit_file` / `delete_file` 都拒绝目标位于 `.backup/` 下（`notes/../.backup/...` 也会在 `resolve()` 之后被拦住），只有 `read_file` 能读回备份。
- 写入先落到同目录的 `.<name>.tmp` 再 `os.replace`，进程中断不会留下半截文档。
- 错误字符串把宿主机绝对路径换成相对路径（`ERROR: 文件不存在：notes/a.md`），不把本机目录结构喂给模型。
- 备份目录结构与被备份文件一致：`notes/a.md` → `.backup/notes/a.md`，同名文件只保留最近一次备份，可用 `read_file(".backup/notes/a.md")` 读回。
- 删除是危险操作：没有 `approval_fn` 时 `Policy` 默认拒绝，文件保持原样。
- `Workspace.list_dir()` 在 Windows 上返回反斜杠，`list_files` 统一转成正斜杠再交给模型。

## 成败判定（不只凭模型自称）

两个 agent 都看本轮真实的 `response.info["tool_calls"]`，而不只是回答文本：

- `FilerAgent` 失败条件：
  - 回答里出现 `ERROR:`；
  - 回答声称"已创建 / 已写入 / 已删除…"，但本轮没有调用 `write_file` / `edit_file` / `delete_file`；
  - 任务文本要求改动文件（写类动词 + `.md` / `.txt` / 文件等线索），但本轮没有任何写操作调用。
- `SearcherAgent` 失败条件：
  - 回答里出现 `ERROR:`；
  - 任务文本要求检索，但本轮没有调用 `web_search` / `fetch_page`；
  - 回答给出了来源 URL，但本轮没有调用检索工具；
  - 既没有 URL，也没有明确说明"未找到 / 抓取失败"。

## 沙箱与隔离

Filer 只读写自己的 `data/workspaces/filer/`，不执行任何代码或命令，因此 `configs/agents.yaml` 里 `needs_sandbox: false`：隔离由独立工作目录、`Workspace.resolve()` 和 `Policy`（删除审批）保证，不需要 Docker。只有 `coder` 会在 Docker 容器里运行生成的代码；如果以后让 filer 执行命令，应把该开关改回 `true` 并显式走 `rt.executor`。

## Workforce 下的工具调用

`camel` 的 `SingleAgentWorker` 会把每个子任务包装成「You must return a valid JSON object… ONLY the JSON object」。HKGAI v3 会照做，于是**完全不调用工具**，只输出内容或一句"文件已创建"。对照实验：

- 同样的任务直接交给 agent（`agent.step(...)`）：工具调用正常，文件真的写入；
- 经过 Workforce：模型直接作答，`response.info["tool_calls"]` 为空。

处理方式：在两个 agent 的 `_before()` 里，给送入模型的消息末尾追加一条执行要求 `NUDGE`（必须调用文件工具 / 检索工具，只输出文字不算完成）。这不改动其他成员的模块，只是约束自己 agent 收到的输入。

实测（Coordinator 提示词保持原样）：加 `NUDGE` 前 s-001 为 0/3，加之后 3/3。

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
.\.venv\Scripts\python.exe -m pytest tests/test_search_tools.py tests/test_file_tools.py tests/test_searcher_filer_agents.py -q
```

测试全部离线：搜索用假的 `SearchToolkit`，抓取 monkeypatch `requests.get` 并给本地 HTML，文件操作使用 `tmp_path` 工作区。不需要 API key、网络或 Docker。

## 端到端验证记录（2026-11-05 / 06，HKGAI `t2_hkgai-v3_fp8_1m_e7`）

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

- `fetch_page` 不做 JS 渲染，也不解析 PDF / docx；对需要登录或强反爬的站点会返回 `ERROR:`。
- `web_search` 依赖 `ddgs`，被限流时返回 `{"error": ...}`，由模型决定是否换关键词重试。
- 搜索结果只取 `k` 条，正文只取一个页面，不做多跳爬取。
- `list_files` 只列一层，不递归。
- `read_file` 默认只返回前 4000 字符，长文档需要显式传 `max_chars=0` 才能读全文。
- 成败判定依赖 CAMEL 的 `response.info["tool_calls"]`；如果上层替换了 ChatAgent 的实现，需要同步调整。
- `NUDGE` 是针对当前模型行为的工程手段，不是通用解法；换模型后建议重跑 s-001 复核。
- Coordinator 的子任务措辞会放大"直接作答"的倾向；如果 B 后续调整 `orchestration/prompts.py`，建议重跑 s-001 观察是否还有必要保留 `NUDGE`。
