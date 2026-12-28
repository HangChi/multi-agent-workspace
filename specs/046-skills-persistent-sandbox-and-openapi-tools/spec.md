# Feature Specification: 046-skills-persistent-sandbox-and-openapi-tools

**Feature Branch**: `feat/046-skills-persistent-sandbox-and-openapi-tools`
**Created**: 2026-12-28
**Status**: In Progress

## 概述（WHAT & WHY）

当前工作台已具备 5 个内置一次性工具与外部 MCP 工具生态，但在复杂多步任务执行、团队 SOP 复用和低门槛接入内部 REST 系统方面仍有三大高价值缺口：
1. **缺少 Agent Skills（`SKILL.md`）渐进式技能包**：MCP 负责「能调什么工具」，而 Skills 负责「按什么 SOP 干活」。直接把所有 SOP 全文塞进系统提示词会迅速撑爆上下文，需要参考 `agentskills.io` 实现「启动仅注入轻量元数据摘要 → 任务命中时按需加载全文与配套 `scripts/`、`references/`」。
2. **沙箱缺乏 Run 级持久会话，且浏览器镜像尚未封装为一等公民工具**：每次 `run_python` / `run_shell` 都起全新一次性容器，前一步安装的依赖与中间文件无法保留；同时仓库已内置 Playwright 浏览器镜像（`aw-sandbox-browser:3.12`），但工具目录尚未暴露可直接调用的 `browser_action` 工具。
3. **接入内部 REST API 必须手写 MCP Server**：企业内部大量服务已有 OpenAPI 3.x / Swagger 文档，需要支持粘贴/上传 JSON 或 YAML 规范 + 鉴权配置即可免代码一键转为可调用的 Agent 工具。

## 范围边界（不含）

- 不做远程公开 Skills 应用商店或第三方可执行二进制自动拉取；技能包脚本仅作为受控文本资源随需读取或在现有隔离沙箱内执行；
- 不改变既有一次性沙箱默认行为（`sandbox_persistent` 默认 `false`，按 Agent 显式开启）；
- 不支持跳过 SSRF 校验的内网穿透代理，OpenAPI 工具严格沿用平台 `net_guard` 边界与 Fernet 密钥环加密。

---

## 用户故事（User Stories）

### US1 — Agent Skills（`SKILL.md`）渐进式加载
作为 member 或 admin，我希望上传/维护包含 `SKILL.md`（YAML frontmatter + Markdown SOP）、`scripts/` 与 `references/` 的技能包（支持私有或团队共享），Agent 执行时仅在系统提示词注入轻量目录，需要时再按需调用 `load_skill` / `read_skill_resource` 加载全文。

- **AC-1.1**：Given 成员创建或导入标准 `SKILL.md`（含 YAML frontmatter `name`、`description`、`tags` 与 Markdown 正文，及可选 `scripts/`、`references/` 文件），When 保存成功，Then 平台自动校验 slug 唯一性并落库；开启 `visibility=team` 后团队成员均可只读发现与使用。
- **AC-1.2**：Given 执行某个 Run 且所属用户可见至少 1 个已启用技能，When Worker 组装系统提示词，Then 仅注入轻量元数据列表（`slug`、`name`、`description`），绝不注入正文全文；同时自动注入 `load_skill` 与 `read_skill_resource` 工具供按需读取。
- **AC-1.3**：Given Agent 在 ReAct 循环中调用 `load_skill(slug)` 或 `read_skill_resource(slug, kind, filename)`，When 技能可见且资源存在，Then 返回完整 SOP 正文或指定脚本/参考文档内容；非法路径遍历（`../`）或不可见技能返回可读拒绝结果。

### US2 — 持久化 Run 级沙箱会话 & 一等公民浏览器工具（`browser_action`）
作为 member 或 admin，我希望为需要多步数据处理或开发任务的 Agent 开启「持久化 Run 级沙箱会话」，并在工具目录中直接勾选 `browser_action` 让 Agent 在隔离 Playwright 容器中浏览网页、点击填表、提取正文与保存截图制品。

- **AC-2.1**：Given Agent 开启 `sandbox_persistent=true`，When 同一次 Run 连续调用多次 `run_python` / `run_shell`，Then 复用同一个 Run 生命周期容器（通过 `exec_run` 执行），保留 `/workspace` 中间文件与已装依赖；Run 结束（无论成功/失败/取消）时强制回收容器与临时资源。
- **AC-2.2**：Given Agent 授权内置工具 `browser_action`，When 模型调用 `browser_action(action="goto"|"extract"|"click"|"fill"|"screenshot", url=..., selector=..., text=...)`，Then 执行器构造安全 Playwright 脚本并在隔离浏览器镜像（`aw-sandbox-browser:3.12`）内运行，遵守既有出网策略与超时限额；`screenshot` 动作自动将截图落盘 `/workspace/output/` 回收为 Run 制品。

### US3 — 声明式 OpenAPI / Swagger 一键导工具
作为 member 或 admin，我希望粘贴或导入 OpenAPI 3.x / Swagger 2.0 规范（JSON 或 YAML）并配置加密鉴权凭证，平台自动解析出可调用接口列表并动态挂载到 Agent 执行循环中。

- **AC-3.1**：Given 成员提交 OpenAPI JSON/YAML 与鉴权方式（`none`/`bearer`/`api_key`/`basic`），When 解析校验通过（URL 通过 SSRF 守卫、凭证经 Fernet 加密存储），Then 自动提取全部可调用 `GET/POST/PUT/PATCH/DELETE` 操作（含路径参数、查询参数与请求体 schema）落库。
- **AC-3.2**：Given 用户存在已启用的 OpenAPI 工具集，When Agent 执行任务，Then Worker 自动为每个操作注册 OpenAI 函数工具（`openapi_<prefix>__<operation_id>`），调用时执行路径/查询参数安全拼装、运行时 SSRF 复核、边界解密认证头，并在返回摘要中严格脱敏。

---

## 验收标准（SC）

- **SC-001**：后端 `ruff check`、`ruff format --check`、`mypy app`、全部既有 `test_catalog.py` 及 046 单元/集成测试全绿。
- **SC-002**：前端 `eslint`、`prettier --check`、`tsc --noEmit`、`vitest run`、`vite build` 全绿。
- **SC-003**：技能资源路径严格拦截目录穿越；OpenAPI 凭证仅存 Fernet 密文、调用边界强制 SSRF 复核；持久沙箱会话在 `finally` 中保证零孤儿容器泄漏。
