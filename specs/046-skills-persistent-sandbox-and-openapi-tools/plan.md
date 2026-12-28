# Implementation Plan: 046-skills-persistent-sandbox-and-openapi-tools

## 架构设计

1. **数据模型与迁移（`0041_skills_sandbox_session_openapi.py`）**：
   - `agent_skills`：`id`, `owner_id`, `slug`（同 owner 唯一）, `name`, `description`, `visibility` (`private|team`), `skill_md`, `scripts_json`, `references_json`, `tags`, `enabled`, `created_at`, `updated_at`。
   - `openapi_toolsets`：`id`, `owner_id`, `slug`, `name`, `description`, `base_url`, `spec_json`, `operations_json`, `auth_type` (`none|bearer|api_key|basic`), `auth_header`, `credential_ciphertext`, `credential_key_version`, `enabled`, `created_at`, `updated_at`。
   - `agents` 表新增 `sandbox_persistent`（Boolean, default `false`）。

2. **Agent Skills（`SKILL.md`）渐进式加载**：
   - `backend/app/services/skill_service.py`：YAML frontmatter 解析器（兼容 `---` 分隔块 + Markdown 正文）、安全文件名校验（禁 `..` / `/` / 控制字符）、CRUD（支持私有 + 团队共享可见性）与轻量发现目录渲染 `format_skills_discovery_catalog(skills)`。
   - `backend/app/executors/skill_tools.py`：`LoadSkillExecutor`（`load_skill`）与 `ReadSkillResourceExecutor`（`read_skill_resource`），挂入 `execute_run.py` 的 `runtime_extra_executors` 与 `_authorize_tool_now`。

3. **持久化 Run 级沙箱会话 & 一等公民 `browser_action` 工具**：
   - `backend/app/executors/sandbox_session.py`：`PersistentSandboxSession` 封装 Run 级长驻沙箱容器（按需延迟启动，继承 `seccomp`、`mem_limit`、`nano_cpus`、`pids_limit`、非 root、独立网络与出网策略；支持多次 `exec_step(language, code, timeout_s)` 并回收 `/workspace/output/` 新增产物；提供幂等 `close()` 在 `execute_run.py` 的 `finally` 中强制清理）。
   - `backend/app/executors/sandbox.py`：为 `SandboxExecutor` 增加 `persistent_session` 与 `image_override` 支持；实现 `BrowserActionExecutor`（`name = "browser_action"`，严格从 `CATALOG` 派生 `schema()`，将结构化动作参数编译为隔离 Playwright 脚本并在 `aw-sandbox-browser:3.12` 中执行）。
   - `backend/app/executors/catalog.py`：注册第 6 个内置工具 `browser_action`（`kind="sandbox"`, `timeout_seconds=120`），并在 `sandbox_executors()` 中一并返回，确保 `test_catalog.py` 单一来源契约全绿。

4. **声明式 OpenAPI / Swagger 一键导工具**：
   - `backend/app/services/openapi_tool_service.py`：支持 JSON / YAML 解析（PyYAML `safe_load`），兼容 OpenAPI 3.x (`servers[0].url` + `requestBody`) 与 Swagger 2.0 (`host`/`basePath` + `in: body`)；自动提取安全规范的 `operations_json`（最多 50 个操作/集），校验 `base_url` SSRF 并用 `CredentialCipher` 加密认证凭证。
   - `backend/app/executors/openapi_tool.py`：`OpenAPIOperationExecutor` 为每个已启用操作生成标准 OpenAI function schema（`openapi_<slug>__<op_id>`），调用时执行路径参数 URL 编码替换、查询参数拼装、JSON body 发送、SSRF 复核与响应截断（上限 32KB）。

5. **前端体验**：
   - 新增 `/settings/skills`（`SkillsAndOpenApiPage.tsx`）：两页签（`Agent 技能库（SKILL.md）` + `OpenAPI 一键导工具`），支持上传/粘贴 `.md` 技能包、管理 `scripts/` & `references/`、粘贴/上传 OpenAPI JSON/YAML 预览解析出的接口并一键启用。
   - 在 `AgentConfigFields.tsx` 与 `AgentForm.tsx` 增加「持久化 Run 级沙箱会话」开关，在工具目录中自然呈现 `browser_action` 浏览器交互工具。
