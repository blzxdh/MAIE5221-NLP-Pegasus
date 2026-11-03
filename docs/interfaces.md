# 模块接口约定（v0.1）

B / C / D 只依赖下面这些接口。接口变更需要在群里同步，并更新本文件。
✅ 表示已实现，🚧 表示占位（调用会抛 NotImplementedError 或功能是简化版）。

## 1. AgentRuntime ✅

```python
from mas.core import AgentRuntime
from mas.orchestration.hitl import console_approval

rt = AgentRuntime("coder", approval_fn=console_approval)   # agent_id ∈ planner / searcher / coder / filer
rt.config       # AgentConfig（来自 configs/agents.yaml）
rt.workspace    # Workspace：该 agent 专属的文件系统
rt.memory       # MemoryManager：该 agent 的记忆
rt.policy       # Policy：网络 / 密钥 / 危险操作审批
rt.executor     # 执行器（按需创建；目前是 LocalExecutor，DockerExecutor 🚧）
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

## 3. Executor ✅（Local）/ 🚧（Docker）

```python
r = rt.executor.run("python main.py", timeout=60)
r.exit_code, r.stdout, r.stderr, r.duration_s, r.timed_out, r.ok
```

- cwd 固定为工作区；危险命令（`rm -rf`、`git push`、`sudo` 等）会调用 `approval_fn`，没有批准就抛 `SandboxViolation`。
- 子进程默认拿不到 API key；只有 `configs/agents.yaml` 中该 agent 的 `secrets` 列出的变量才会注入。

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
mem.reflect(ep, model)                         # 🚧 目前返回 []
mem.stats()                                    # ✅ {episodes, success_rate, avg_duration_s, lessons}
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
agent.save_chat()           # 对话记忆写入 data/memory/<agent_id>/chat.jsonl
```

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

## 7. 调度 ✅（基础）

```python
from mas.orchestration.planner import build_workforce, run_task
wf = build_workforce({"searcher": s, "coder": c, "filer": f}, model=create_model())
task = run_task(wf, "高层任务", task_id="t-001")   # -> camel.tasks.Task（state / result）
```
