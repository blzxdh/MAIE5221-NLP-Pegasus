# 接入团队 starter

以下步骤是接入建议，尚未在 `blzxdh/MAIE5221-NLP-Pegasus` 上执行。当前模块没有假定 starter 使用某个 BaseAgent、框架或异步协议。

## 1. 先取得并检查源码

在有仓库权限的终端中：

```bash
git clone https://github.com/blzxdh/MAIE5221-NLP-Pegasus.git
cd MAIE5221-NLP-Pegasus
git status
git switch -c feature/agent2-search-day1-day2
```

已经克隆过则直接进入现有仓库。创建分支前检查当前分支和未提交修改，保留自己的已有工作。先阅读 starter 的 README、依赖文件、Agent 基类和任务路由入口，按它的说明跑通原始示例。

## 2. 放入模块

确认没有同名文件后，将本交付的 `agent2/` 目录复制到 starter 的 Python 可导入位置。若项目已有 `agent2` 模块，先比较内容，不要直接覆盖。

把 `ddgs==9.16.1` 合并到团队原有依赖文件；不要用本交付的 `requirements.txt` 整体替换团队依赖。将 `schemas/`、`examples/search_task.json`、测试和说明放入团队约定的位置，处理同名冲突。

## 3. 给 Agent1 接一个调用入口

先使用与具体框架无关的同步调用：

```python
from agent2 import WebSearchAgent

search_agent = WebSearchAgent()

def handle_search_task(task):
    return search_agent.run(task)
```

Agent1 只传 `task_id`、`query`、`context`、`top_k`。若上层消息还包含 `type`、`sender` 等字段，应由路由层拆出 Agent2 的请求字段；本接口会拒绝未知字段。

如果 starter 要求继承 BaseAgent，在其规定的方法中调用 `search_agent.run(task)`，并按真实消息协议打包响应。若它采用 asyncio，可用 `await asyncio.to_thread(search_agent.run, task)` 避免在事件循环中直接执行同步搜索；取消等待不等于终止底层网络请求，严格执行期限可留到 sandbox 阶段实现。

不要将 `metadata.is_mock=true` 的结果用于最终系统评测。真实失败应保留错误状态，由 Agent1 决定重试、换关键词或询问用户。

## 4. 验证与提交

先跑团队原有检查，再运行本模块的单元测试、离线调用和真实搜索，最后验证 Agent1 能正确处理 `success`、`no_results` 和 `error`。在实际接入前，不能把独立 Python 调用当作已完成团队联调。

在真实完成的工作节点提交，例如接口、搜索实现、测试与说明。提交信息可分别使用 `Define Agent2 search contract`、`Add basic web search provider`、`Test and document Agent2 search`。按照实际开发时间保留记录，不回填日期，也不把本交付包装成此前多天的开发历史。

检查差异后推送自己的功能分支并创建 PR，由团队一起确认接口。当前交付没有执行仓库推送或创建 PR。
