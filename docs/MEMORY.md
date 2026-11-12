# 公共结果与记忆接口

## 执行证据和业务验收

`mas.results.ToolResult` 把工具结果整理为 `ok`、`exit_code`、`timed_out`、`output`、`error`。
非零退出码、超时、`ERROR:` 文本和明确的错误对象不能记录成成功。没有可靠状态的文本或数据返回 `ok=None`。
原工具返回值不强制改型；规范化结果位于 `response.info["tool_results"]`，经历里的动作也保留相同状态与退出信息。

`MasAgent` 的默认任务结果是以下三种之一：

- `success=True / status=succeeded`：业务验收函数或子类的客观验收通过。
- `success=False / status=failed`：执行出错、工具失败或验收未通过。
- `success=None / status=unverified`：没有足够的验收证据。模型有回复、读取工具成功，都不能单独证明任务已完成。

业务验收可以继续重写 `judge_success`，也可以传入 `result_validator(response) -> bool`：

```python
agent = MasAgent(
    runtime, "使用工具完成文件任务", model=model, tools=file_tools,
    result_validator=lambda response: runtime.workspace.exists("answer.md"),
)
response = agent.step("生成 answer.md")
response.info["task_outcome"]  # success/status/task_id/parent_id/error
```

上面的文件存在判断只是简单示例，正式验收还应检查文件内容及本任务是否产生了预期变更。
Coder 保留自己的真实测试、最新代码快照及 Git-only 验收，不要求所有任务都跑 pytest。
Workforce 注册公共 worker 后，会将应用验收写入结构化 `TaskResult`，模型的 `failed=false` 不能覆盖未验收或失败状态。

经历的 `status` 区分运行中和已结束但未验证；`ended_at` 判断是否结束。`stats()` 中未验证经历不计为成功，
另有 `verified_episodes` / `unverified_episodes`。这些数字是经历统计，不是顶层任务或子任务的评测完成率。

## 自动经验维护

`configs/agents.yaml` 中 `memory.auto_reflect: true` 为默认值，也可以逐个 agent 传 `auto_reflect=False`。
每次已验收的成功或失败经历结束后：

1. 使用独立、没有工具的模型会话反思，不污染执行 agent 的对话。
2. 接收最多两个 ADD / EDIT / AGREE / REMOVE 操作，先验证整批字段、长度、类型和经验 id。
3. 原子更新该 agent 的 `lessons.json`；相同内容的 ADD 不重复创建。AGREE 不是执行成功，不增加成功次数。
4. 按规则清理已使用至少五次且可靠度低于 0.3 的经验，保留 `pruned.jsonl` 决策记录。闲置淘汰需要显式指定天数。
5. 下一任务检索经验，作为低于系统约束和当前任务的参考信息注入。

未验证结果不生成学习经验、不增加经验的使用/成功计数。反思返回非法 JSON、引用其他经验库的 id 或输出异常操作时，经验库不变。
反思失败不会改变任务的业务验收结论，调用方可查看 `response.info["memory_warnings"]`。
原始经历、反思操作、经验以及对话在落盘前脱敏；真实凭据不能作为工具参数或用户消息传入。

普通 `StubModel` 没有反思能力，默认跳过模型反思；离线实验可显式注入独立 `reflection_model`。

## 对话恢复与并发边界

普通 agent 默认自动保存完整回合，新建同一 agent 的实例时读取已有对话。当前应用的 system message 不从历史中覆盖。
重复保存不会重复追加；默认保留最近 20 个用户回合，并限制为 2MB，按完整回合裁剪。
损坏或混入其他 agent 的文件保留原样并报告告警。模型请求异常时，不保存未完成的工具调用回合。

`clone(with_memory=False)` 仍是新对话；它产生的完整回合追加到所属 agent 的持久记录，供新实例恢复，
而不是覆盖其他 clone 的记录。Coder 的显式新任务仍会重置当前会话和验收状态。
同一 agent 的公共 step/astep 按线程锁串行，经验的增改删和计数使用同进程共享的读改写锁。
当前不承诺多个独立 OS 进程同时修改同一记忆库的事务安全；多进程部署应使用独立数据根目录或增加进程级存储锁。

## Planner 与其他成员

Workforce 构造后才包装最终的协调者和任务规划者，避免 CAMEL 重建普通 ChatAgent 丢失钩子。
两者共享 planner 的经验库，使用不同对话文件；运行时传入顶层 task_id。
Worker 在实际借出克隆时绑定子任务 ID 和直接父任务 ID，在归还池前清理。
异步任务上下文随 `asyncio.to_thread` 传递，Coder 和 Searcher 的执行记录使用同一组 ID。
规划结构验收只代表该阶段输出符合指定 schema，不代表最终用户目标完成。Workforce 自身按阶段重置对话的行为保留，长期经验仍可检索。

Searcher 分支的域名/检索历史是专项策略，不由这里重复实现或替换。其自定义执行流程可以调用公共记忆接口。
批量评测对 expect 的验收、跨 agent 文件交接和完整聊天路由仍由相应模块接入。

## 验证

```bash
python -m pytest -q
python scripts/smoke_memory.py
MAS_DOCKER_TESTS=1 python -m pytest -q
```

`smoke_memory.py` 使用固定离线模型和真实的工具参数校验，演示失败 → 保存经验 → 新实例检索 → 改变参数 → 通过校验。
模拟模型和固定任务仅证明工程链路成立，不能当作真实 DeepSeek/HKGAI 上的学习收益或性能测量。
