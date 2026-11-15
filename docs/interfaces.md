# 模块接口约定（v0.2）

B / C / D 只依赖下面这些接口。接口变更需要在群里同步，并更新本文件。
✅ 表示已实现，🚧 表示占位（调用会抛 NotImplementedError 或功能是简化版）。

## 1. AgentRuntime ✅

```python
from mas.core import AgentRuntime
from mas.orchestration.hitl import console_approval

rt = AgentRuntime("coder", approval_fn=console_approval, backend="docker")
rt.config       # AgentConfig（来自 configs/agents.yaml）
rt.workspace    # Workspace：该 agent 专属的文件系统
rt.memory       # MemoryManager：该 agent 的记忆
rt.policy       # Policy：网络 / 密钥 / 危险操作审批
rt.executor     # 按需创建；所有需要执行环境的 agent 默认 DockerExecutor，失败不降级
rt.close()      # 清理容器；也可以使用 with AgentRuntime("coder") as rt
```

## 2. Workspace ✅

```python
ws = rt.workspace
ws.write_text("notes/a.md", "# 标题")     # 自动创建父目录
ws.read_text("notes/a.md")
ws.append_text("log.txt", "...")
ws.list_dir(".")                           # -> ["notes/"]
ws.exists("notes/a.md")
ws.delete("notes/a.md")                    # 调用前必须先 rt.policy.check(Action(..., "file_delete", path))
ws.resolve("a/b.txt")                      # -> Path；越界（../、绝对路径、符号链接）抛 SandboxViolation
```

## 3. Executor ✅（Local / Docker）

```python
r = rt.executor.run("python main.py", timeout=60)
r = rt.executor.run_argv(["python", "a file.py", "literal & argument"], timeout=60)
r.exit_code, r.stdout, r.stderr, r.duration_s, r.timed_out, r.ok
```

- 所有需要执行环境的 agent 默认 Docker；镜像须提前构建，Docker / 镜像不可用会抛错，不会转到宿主机执行。`run / eval / coder` 的 `--backend docker|local` 明确选择后端，默认 `docker`。
- Docker 仅挂载该 runtime 的工作区到 `/workspace`，使用非 root 用户并设置网络、内存、CPU 和进程数限制。命令串行执行；超时销毁整个容器，下一次命令重建，工作区文件保留。
- `run_argv` 不经过 shell，文件名 / Git 提交信息等应作为独立参数传入；`run` 是显式 shell 命令接口。两者都会执行 Policy 检查，但正则审批不是任意代码的权限防火墙。
- 普通执行不注入 DeepSeek / HKGAI / GitHub 凭据，即使旧配置的 `secrets` 列出这些变量也不注入；长期容器没有宿主机密钥。Agent 3 的 GitHub 推送使用独立只读 bundle 凭据容器，见 `AGENT3.md`。
- `AgentRuntime("coder", backend="local")` 仅用于可信本地调试，没有文件系统 / 网络隔离。原有显式 `prefer_docker=False` 调用保持兼容；与 `backend` 冲突时抛错。正式运行生成代码必须使用 Docker。
- `run / eval` 会在创建模型前准备执行环境；构建失败、正常返回、任务异常或中断都清理已经创建的容器。单独创建 runtime 时，用 `with AgentRuntime(...)` 或 `close()` 清理。
- `DockerExecutor.as_terminal_toolkit()` 暂不开放，防止绕过公共审批与超时清理；工具通过 `run / run_argv` 接入。

## 4. MemoryManager

```python
mem = rt.memory
lessons = mem.recall("任务描述", k=3)          # ✅ 关键词 × 置信度（BM25 🚧）
mem.format_lessons(lessons)                    # ✅ -> 可拼进提示词的文本
ep = mem.start_episode("任务描述", task_id="t-1")
ep.log_action(tool="shell_exec", args={...}, ok=True, output="...")
mem.finish_episode(ep, success=True, result="...", used_lessons=[l.lesson_id for l in lessons])  # ✅
mem.add_lesson("经验内容", tags=["pip"], kind="failure_avoidance")   # ✅
mem.apply_operations([{"op": "ADD" | "EDIT" | "AGREE" | "REMOVE", ...}])  # ✅
mem.reflect(ep, model)                         # ✅ 验证反思 JSON 后原子应用经验操作
mem.prune()                                    # ✅ 淘汰已有充分失败证据的低可靠度经验
mem.stats()                                    # ✅ 含 verified_episodes / unverified_episodes
```

> 使用 `MasAgent` 时，recall 与 record 会在 `step()` / `astep()` 中自动完成，一般不需要手动调用。

## 5. MasAgent ✅

```python
from mas.core.base_agent import MasAgent

class CoderAgent(MasAgent):
    def judge_success(self, response, exc):    # 按自己的标准判定成败
        ...

agent = CoderAgent(rt, "system prompt", tools=CodeTools(rt).get_tools())
agent.step("任务")          # 自动：检索经验并注入 → 调用 CAMEL ChatAgent → 记录经历
agent.save_chat()           # 默认已自动保存；手动调用也不会重复追加
```

公共基类默认将缺少业务验收的回复记录为 `unverified`，不把模型有回复当作成功。
工具的规范化执行状态在 `response.info["tool_results"]`；任务验收在 `response.info["task_outcome"]`。
可重写 `judge_success` 或传 `result_validator(response) -> bool` 检查真实产物。
已验收的经历默认自动反思；普通 StubModel 不自动生成反思，离线验证需注入专用模型。
完整的学习、持久化和并发边界见 [公共记忆说明](MEMORY.md)。

## 6. MasToolkit ✅

```python
from mas.core.toolkit import MasToolkit

class MyTools(MasToolkit):
    TOOL_METHODS = ("do_something",)

    def do_something(self, path: str) -> str:
        """一句话说明（LLM 会看到）。

        Args:
            path: 参数说明（LLM 会看到）。
        """
        try:
            return self.rt.workspace.read_text(path)
        except Exception as e:
            return f"ERROR: {e}"
```

- 必须有类型注解和 Google 风格 docstring（CAMEL 会据此生成 tools schema）。
- 出错时返回字符串，不要抛异常。

Agent 3 的工具继续返回结构化字典（至少 `ok`，失败含 `error`），并保留真实成败验收。
公共层规范化其余工具的返回值用于记录，不强制修改其他成员的工具接口。

## 7. 调度 ✅（基础）

```python
from mas.orchestration.planner import build_workforce, run_task
wf = build_workforce({"searcher": s, "coder": c, "filer": f}, model=create_model())
task = run_task(wf, "高层任务", task_id="t-001")   # -> camel.tasks.Task（state / result）
```

`build_workforce` 在派发任务时，为实际借出的 worker 克隆设置
`current_task_id = Task.id`、`current_parent_id = Task.parent.id`。根任务的 `parent_id` 为 `None`。
池归还和异常结束时清理绑定，重试保留原有子任务 ID。Coder 和 Searcher 的自定义执行入口也读取此绑定，
因此各 agent 的 episodes 可以沿 `parent_id` 关联到 Planner 的任务树。

## 8. Agent 3 独立任务入口

`CoderAgent.execute_task(CoderTask(...), max_rounds=3)` / `aexecute_task` 返回 `CoderTaskResult`。任务包含 task_id、parent_id、required_tools、test_path、输入文本和上下文；结果包含 success/status、tests/git、带 hash 的相对路径产物与 handoff。默认验收 `run_tests`；Git-only 任务显式传 `required_tools=("git_commit",)` 等目标。状态为 completed、needs_input、budget_exhausted、cancelled 或 failed。详细契约与示例见 [AGENT3.md](AGENT3.md)。

`from mas.orchestration.planner import PlannerCoder` 提供同步显式桥接：`dispatch(task)` 保存 needs_input 任务，`resume(task_id, inputs=..., context=...)` 生成新子任务续跑，parent_id 指向原任务，沿用工作区与验收目标。桥接器状态仅在内存中，调用方串行使用；不自动获取资料或转发给其他 agent。

`coder.cancel_task()` / `bridge.cancel()` 为合作式取消。取消异步 `aexecute_task/astep` 时，先请求停止，再等待当前线程退出与工作区锁释放，最后抛 CancelledError；当前同步模型/工具操作仍受其超时约束，不强杀。取消与交接会阻止后续工具、模型调用和自动反思。接口与停点边界见 [AGENT3_ACCEPTANCE.md](AGENT3_ACCEPTANCE.md)。

现有 `step/astep/clone` 兼容 CAMEL worker，默认按代码任务验收，输出的 `TaskResult.failed` 由真实工具证据决定。没有接管 Planner、消息转发或跨 agent 文件复制。
