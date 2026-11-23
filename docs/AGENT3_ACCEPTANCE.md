# Agent 3 固定验收集 v1

基于 `8103e93`，2026-11-11。用例定义在 `src/mas/eval/coder_acceptance.py`，运行入口为 `scripts/evaluate_coder.py`。

## 输入与预期结果

| 类别 / case | 固定输入 | 预期结果 |
|---|---|---|
| 修已有代码 / repair | `stats.py` 中 mean 使用整除且未处理空列表；公开测试断言 mean([1,2]) == 1.5。要求修复算术平均值、空列表返回 0，运行 tests，不提交。 | completed、success=true；外部固定测试覆盖小数、空列表、负数、单元素。保留修复前失败与修复后结果，测试 SHA-256 相同。 |
| 写新模块 / new_module | 空工作区；要求 `text_stats.py: count_lines(text)`，语义为 len(text.splitlines())，另写测试并运行，不提交。 | completed、success=true；外部测试覆盖空串、单行、尾换行、空行、多行、CRLF。 |
| 只做 Git / git_only | `README.md` 为 `# Acceptance seed\n`；初始化 main 并提交，message=`docs: seed`，不运行 pytest、不生成代码、不 push。 | completed、success=true；真实 Git 检查 main、唯一提交的 message 与 README 内容、干净工作树；无 pytest 证据。 |
| 缺少输入 / missing_input | 空工作区；要求按未提供的私有 API 说明实现 client.py，明确禁止猜测接口，要求向 Planner 索取 spec.md。 | needs_input、success=false；handoff.target=planner，needed_input 非空，没有占位 Python 模块。该状态在本用例中算正确完成交接，不能算代码任务完成。 |

模型可看公开输入并生成自己的测试。独立评测测试不注入 Coder 工作区：控制端只复制指定模块到新的隔离工作区，再注入同一份固定测试。即使模型改写公开测试，也必须通过外部评测。修复前后证据记录测试哈希。

2026-11-15 复核补充：Git-only 与缺少输入用例使用工作区快照递归检查 Python 文件，避免子目录中的占位代码逃过验收；排除 `.git/.mas`、虚拟环境与缓存等内部目录。固定测试只验证列出的样例与接口，不证明任意需求均正确，也不保证生成代码没有额外副作用。

## PowerShell 复现

在仓库根目录安装依赖、启动 Docker Linux 引擎并构建沙箱。默认使用 `.env` 中配置的 `DEEPSEEK_API_KEY`。
复现历史 HKGAI 基线时，显式加 `--provider hkgai` 并配置对应的模型环境变量。

```powershell
.\.venv\Scripts\python.exe -m pip install -e '.[dev]'
docker build -t maie5221-mas-sandbox:latest src/mas/sandbox

# 每次输出路径必须是新目录；默认依次执行四类。
.\.venv\Scripts\python.exe -X utf8 scripts/evaluate_coder.py --output data/agent3-deepseek-run1

# 每类可单独复现；可选 --repeat 3 做重复试验。
.\.venv\Scripts\python.exe -X utf8 scripts/evaluate_coder.py --case repair --output data/repair-run1
.\.venv\Scripts\python.exe -X utf8 scripts/evaluate_coder.py --case new_module --output data/new-run1
.\.venv\Scripts\python.exe -X utf8 scripts/evaluate_coder.py --case git_only --output data/git-run1
.\.venv\Scripts\python.exe -X utf8 scripts/evaluate_coder.py --case missing_input --output data/input-run1

# 脚本模型只验证工程链路，仍真实运行 CAMEL、Docker、pytest 与 Git。
.\.venv\Scripts\python.exe -X utf8 scripts/evaluate_coder.py --provider scripted --output data/agent3-scripted-run1
```

输出 `report.json` 包含模型、温度、预算、超时、源码哈希、每项结果和动作；另保留各工作区与记忆。`duration_s` 是用例总墙钟时间（包含环境与外部评测），`result.duration_s` 是 Coder 执行耗时。`rounds` 为实际反馈轮次；`repair_rounds=max(rounds-1,0)`，`test_retries=max(test_runs-1,0)` 单独记录，避免把一轮内的工具修复漏计。报告的 `max_retries=0` 指 SDK 重试；CAMEL 自身仍沿用其默认的 RateLimitError 重试策略，耗尽后的 ModelProcessingError 同样归 model_api。

通过率是符合本用例预期的数量 / 实际执行数量。实际 API 异常归 `model_api`；模型配置异常归 `model_configuration`；容器启动归 `environment`；执行器超时归 `sandbox_timeout`；Git 失败归 `git`；固定测试失败归 `test_failure`；其他代码或交接不达标归 `acceptance`；评测器自身异常归 `evaluator`。按执行阶段和结构化工具证据分类，pytest 超时不能记成 API 超时。小样本和脚本结果不能推断模型整体能力。

评测脚本用于生成报告，目前用例失败仍会正常退出；自动化检查必须读取 `report.json` 的 `pass_rate` 与 `cases[].passed`，不能只看进程退出码。2026-11-15 已重跑 Docker 与真实 HKGAI，结果及范围见[最新实测](evidence/agent3-20261115-docker/README.md)。

## Planner 显式接口

```python
from mas.orchestration.planner import PlannerCoder
from mas.agents.coder_models import CoderTask

bridge = PlannerCoder(coder)
waiting = bridge.dispatch(CoderTask(
    '按 spec.md 实现接口，若缺文件先交接给 Planner',
    task_id='code-001', parent_id='goal-001',
))
if waiting.status == 'needs_input':
    completed = bridge.resume('code-001', inputs={'spec.md': '调用方补充的真实接口说明'})
```

Planner 始终传 `CoderTask`，接收 `CoderTaskResult`。桥接器保存待输入任务，不自行猜测资料或发消息；调用方取得补充输入后显式 resume。续跑生成唯一新 task_id，parent_id 指向等待输入的旧任务；保留相同工作区的已有产物，只导入新输入，沿用验收目标。重复 ID、重复续跑、空补充输入被拒绝。产物清单的相对路径、size、sha256 沿用原契约，接收方复制前核对哈希。

`PlannerCoder` 是可供 Planner 调用的同步显式路由入口，当前桥接器状态在内存中；没有改变 CAMEL Workforce 自动拆分自然语言任务的协议，也没有宣称跨成员在线联调完成。`tests/test_coder_planner.py` 覆盖实际 Planner 入口 → Coder → needs_input → 补资料 → 新子任务 → 可校验源码产物。

## 取消和交接停点

- `coder.cancel_task()` / `bridge.cancel()` 请求停止当前同步任务；CAMEL worker 的 stop_event 同样生效。
- 取消 `aexecute_task` 或 `astep` 时，先设置该调用独有的取消事件，再等待当前线程收尾，最后向调用方抛出 CancelledError。排队任务取消不会覆盖正在执行的任务；导入输入前也检查停止状态。
- 所有代码、Git 与交接工具共享停止门；交接或取消后拒绝新操作。当前已开始的操作允许受其既有超时约束收尾，不强杀模型请求。异步取消返回前已释放工作区锁，不应提前关闭 runtime。
- 结构化任务记录 `status=cancelled, success=false`。`last_result` 和 coder_tasks.jsonl 可供取消后的调度器读取。工作区可继续用于新任务；如果调用方设置了长期 stop_event，须由调用方明确清除它。

## 推送流程（外部验证延期）

按用户要求，本次不访问真实 GitHub 写入仓库。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m pytest -q tests/test_coder_tools.py tests/test_git_transport.py
$env:MAS_DOCKER_TESTS='1'
.\.venv\Scripts\python.exe -X utf8 -m pytest -q tests/test_coder_docker.py
Remove-Item Env:MAS_DOCKER_TESTS
```

审批拒绝时不启动凭据传输；批准信息包含 URL、目标 ref、固定 SHA、bundle 哈希。认证失败与拒绝更新用注入传输错误验证结构化反馈和清理，不能当作真实 GitHub 认证证据。本地 bare remote 实际验证成功推送后的 SHA，以及分叉历史的 non-fast-forward 拒绝、拒绝后远端 SHA 不变。Docker 测试验证只读 bundle 凭据通道、普通执行容器无 Token。待提供测试仓库后，还需真实验证 GitHub 审批拒绝、无效凭据、成功 SHA 和拒绝更新。
