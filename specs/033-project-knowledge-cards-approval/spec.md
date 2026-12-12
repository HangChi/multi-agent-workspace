# 033：项目共享上下文 + IM 原生通知卡片 + 高风险工具审批门禁

分支：`feat/033-project-knowledge-cards-approval`　对应 backlog：#7、#3、#8

## US1（#7）项目共享指令与知识库
- 项目 owner 可维护「项目指令」（`projects.instructions`，≤8000 字）与「知识库文档」（`project_knowledge_docs`，每篇标题≤200、正文≤20000，每项目≤30 篇）。
- 该项目下任何需求的执行（Agent / router / pipeline / map_reduce / 追问）自动在提示词前注入 `## 项目共享指令` 与 `## 项目知识库`（指令≤4000 字、知识库合计≤12000 字，超长截断并标注）。
- 读：owner ∪ 成员；写：仅 owner（成员 403，陌生人 404）。

## US2（#3）IM 原生通知卡片
- 通知通道 `kind` 扩展为 `webhook | feishu | wecom | dingtalk | slack`。
- 非 webhook 通道按各平台原生格式投递（飞书 interactive 卡片、企微/钉钉 markdown、Slack blocks），不再带通用 JSON。
- 保存/投递前仍走 `net_guard` SSRF 校验；webhook 行为零变化。

## US3（#8）高风险工具人工审批门禁
- Agent 新增 `approval_tools`（需审批的工具名子集，目录工具或 `mcp_*`）。
- 运行中模型调用这些工具时，Run 进入 `needs_input` 并写入 `result.pending_approval`（工具名 + 参数键），工具**不执行**。
- `POST /runs/{id}/approve {decision: approve|reject, note?}`：批准 → 该工具写入 `result.approved_tools` 后恢复执行；拒绝 → 注入「用户拒绝使用该工具」继续。待审批时 `reply` 返回 409。
- 前端：Agent 表单逐工具「需审批」开关；运行详情页审批卡片。

## 成功标准
后端 ruff/mypy/pytest 全绿；前端 lint/format/typecheck/test/build 全绿。
