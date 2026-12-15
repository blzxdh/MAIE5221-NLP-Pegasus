# Pegasus

**MAIE 5221 · 多智能体协作系统**

Pegasus 是一个在本机运行的多智能体任务台。你可以把一组会议室预订记录交给团队，先让它生成用量报告，再在同一会话中要求补上统计表。任务台会显示谁在处理哪一步、哪些检查已经通过，以及最终文件保存在哪里。

- **团队协作**　Planner 拆解任务、安排依赖并汇总结果。也可以在「发送给」里选择一位成员，单独处理一件事。
- **交付核验**　代码任务可以运行测试，文档任务可以回读文件。任务台区分已完成、未验证和失败的结果，便于定位卡住的步骤。
- **多轮任务**　同一会话保留消息、工作区和产物。不同会话独立保存，方便切换项目或比较不同尝试。
- **经验复用**　每个成员可以从有明确验收结果的任务中总结经验，在后续任务中检索。未验证的结果不会写入经验库。

## 快速开始

以下命令适用于 macOS 和 Linux。项目支持 Python 3.10–3.14，示例使用 Python 3.12。已有本地副本时，直接在仓库根目录开始第 1 步。

```bash
git clone https://github.com/blzxdh/MAIE5221-NLP-Pegasus.git
cd MAIE5221-NLP-Pegasus
```

### 1. 安装并体验任务台

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
./start-ui --demo
```

浏览器会自动打开。点击「填入示例」并发送，在右侧「会话文件」中打开 `demo-brief.md`。离线演示使用固定内容，可以体验任务分派、进度和文件预览，无需 API 密钥或 Docker。

如果浏览器没有打开，访问终端打印的本机地址即可。按 `Ctrl+C` 停止服务。

### 2. 运行真实任务

启动 Docker Desktop 或 Docker Engine，构建执行环境，并在首次使用时创建本地配置文件。

```bash
docker build -t maie5221-mas-sandbox:latest src/mas/sandbox
test -f .env || cp .env.example .env
```

在 `.env` 里填写所选模型的配置，再运行对应的启动命令。请将密钥保留在本机。

| 模型服务 | 在 `.env` 中设置 | 启动命令 |
| --- | --- | --- |
| DeepSeek（默认） | `DEEPSEEK_API_KEY`，模型名可沿用模板 | `./start-ui` |
| HKGAI | `HKGAI_API_KEY`、`HKGAI_BASE_URL`、`HKGAI_MODEL` | `./start-ui --provider hkgai --env-file .env` |

如果本地已有 `.env.pegasus-deepseek`，默认启动脚本会优先使用其中的同名设置。要明确使用 `.env`，运行 `./start-ui --env-file .env`。

默认团队包含 Planner、Coder 和 Filer。网页检索默认关闭，模型调用仍需联网。

### 3. 试一次多轮交付

在「团队群聊」中发送下面的任务。也可以点击 **＋** 载入文本，使用 `Enter` 发送、`Shift+Enter` 换行。

> 请按会议室统计有效预订的总分钟数和取消次数。已取消的预订不计入时长。把结果写成 Markdown 表格，保存为 `room_usage.md`，然后回读文件核对数据。
>
> - Cedar，09:00–10:00，已确认
> - Cedar，11:00–11:30，已确认
> - Elm，13:00–14:15，已确认
> - Elm，16:00–16:30，已取消

等第一轮完成，在同一会话中继续发送。

> 请更新刚才的 `room_usage.md`，保留原表，新增合计行，并在表下指出使用时间最长的会议室。

打开文件即可核对结果。Cedar 应为 90 分钟，Elm 应为 75 分钟，合计 165 分钟，另有 1 次取消。第二轮的文件应保留原表，并指出 Cedar 使用时间最长。

## 会话与本地文件

可以在任务台新建、重命名和切换会话。使用相同配置重启后，可以继续上次的会话。如果某一轮在运行中被中断，请先检查已有产物，再决定是否重试。

| 位置 | 内容 |
| --- | --- |
| `data/ui/<会话>/` | 会话状态、消息和各成员的工作区 |
| `data/exports/<会话>/round-01/<角色>/` | 第一轮自动导出的文件，后续轮次分别保存在 `round-02`、`round-03` 等目录 |

「会话文件」提供预览和下载，已导出的文件也会显示本地保存路径。设置 `MAS_DATA_DIR` 可以更改默认的 `data/` 目录。

## 按场景组建团队

课程任务包通常将角色说明和任务正文分开提供。启动时用 `--scenario` 指定角色说明，Pegasus 会根据角色名称和职责匹配工具。请把示例路径换成实际文件路径。

```bash
./start-ui --scenario "/path/to/01_role_initialization.md"
```

网页打开后，先核对成员列表，再把第一题的**任务正文**发到团队群聊。后续题目如果依赖前一题的文件，请留在同一会话中继续。

也可以自己编写角色说明。每个角色用一个二级标题，括号内是唯一的成员 ID，下面写职责。下面的例子可以保存为 `team.md`，通过 `./start-ui --scenario team.md` 加载。

```markdown
## Team Lead (lead)
协调团队，明确交付要求，检查最终报告。

## Editor (editor)
根据给定材料编写 Markdown 报告，保存后回读核对。
```

如果需要固定分工，可以复制 [团队配置](configs/agents.yaml)，为每位成员指定 `kind`、`role` 和 `description`。准备好下节的检索镜像后，运行 `./start-ui --team configs/agents.yaml` 加载仓库提供的四角色团队。

| 角色类型 | 负责的工作 | 实现与说明 |
| --- | --- | --- |
| Planner | 安排子任务顺序、处理澄清请求、汇总交付结果 | [任务编排](src/mas/orchestration/) |
| Searcher | 检索资料、读取网页正文、保留来源链接 | [资料检索](docs/AGENT2.md) |
| Coder | 编写代码、执行测试、根据失败结果修复并交接文件 | [代码执行](docs/AGENT3.md) · [验收方法](docs/AGENT3_ACCEPTANCE.md) |
| Filer | 读写文档、备份修改前的版本、核对文件内容 | [文件管理](docs/AGENT4.md) |

### 可选的网页检索

使用含 Searcher 的团队前，先在仓库根目录构建检索镜像。对于只需处理所给材料的课程任务，保留场景默认设置即可。

```bash
docker build -t maie5221-agent2-sandbox:latest -f agent2_day1_day2/Dockerfile .
```

场景明确需要联网时，加上 `--allow-search`。默认使用 DeepSeek Search，需要 `DEEPSEEK_API_KEY`。若希望改用容器内的 DDGS，可再加 `--search-provider ddgs`。

```bash
./start-ui --scenario "/path/to/01_role_initialization.md" --allow-search
```

## 命令行与验证

安装后可在已激活的虚拟环境中执行 `mas --help`。命令行通过 `.env` 里的 `MAS_LLM_PROVIDER` 选择 `deepseek` 或 `hkgai`。

`mas chat` 使用默认四角色配置，启动前请准备好上面的两个镜像。直接输入任务交给团队，在消息开头加 `@filer` 等成员标识可发起私聊。输入 `/agents` 查看成员，`/history` 查看记录，`/quit` 退出。

### 离线检查

```bash
python -m pytest -q
python scripts/smoke_memory.py
```

第一条命令运行默认测试集。第二条使用固定的离线模型，演示如何记录一次失败并在新实例中检索相关经验。真实模型的任务表现需要另行评估。

更多实现细节见 [场景解析](src/mas/scenarios.py)、[模块接口](docs/interfaces.md)、[记忆与对话恢复](docs/MEMORY.md) 和 [执行环境](docs/AGENT3_SANDBOX.md)。项目使用的第三方库及版本约束列在 [pyproject.toml](pyproject.toml) 中。
