# Research & Architecture Decisions: 054 降本增效与企业安全合规治理

## R1. LLM Prompt Caching 断点注入与跨供应商缓存计费口径

- **Decision**:
  - 在 `backend/app/executors/llm.py` 中新增：
    1. `extract_cached_tokens(usage) -> tuple[int, int]`：统一解析 OpenAI (`prompt_tokens_details.cached_tokens`)、Anthropic (`cache_read_input_tokens`, `cache_creation_input_tokens`)、DeepSeek (`prompt_cache_hit_tokens`) 与 Gemini 兼容格式。
    2. `cached_input_multiplier(model) -> float`：Claude / DeepSeek / Gemini 返回 `0.1`（90% 折扣），OpenAI / 默认返回 `0.5`（50% 折扣）。
    3. `usage_to_cost_breakdown(model, usage, custom_price_usd_per_1k)`：返回 `(actual_micros, saved_micros, cached_tokens, cache_creation_tokens)`，对 `cached_tokens` 强制钳位 `0 <= cached <= prompt_tokens` 防止负费用；既有 `usage_to_cost_micros` 内部直接调用它，100% 兼容原有签名与旧单测（旧单测不传 cached_tokens 时行为丝毫不差）。
    4. `apply_prompt_cache_breakpoints(messages, model)`：当 `settings.llm_prompt_caching_enabled=True` 且模型为 `claude` / `anthropic`（或显式支持 `cache_control` 的模型）且 system 消息字符数 ≥ 2000 时，将 system 消息转为带 `cache_control: {"type": "ephemeral"}` 的内容块；若上游网关因不支持 `cache_control` 抛错，捕获后自动剥离回退常规消息重试一次，零风险不中断运行。
  - 在 `LLMResponse` 增加 `cached_tokens: int = 0`、`cache_saved_micros: int = 0` 字段；`runner.py` 写入 `Step.content["usage"]`（保留 `cached_tokens` / `cache_saved_micros`），并在 `Run.result["cache_stats"]` 累计整次运行的 `prompt_tokens`、`cached_tokens`、`cache_saved_micros`；`stats_service.py` 在 `overview` 与 `billing_report` 中汇总 `cache_stats`。
- **Rationale**: 既零侵入保持旧单测全绿，又能为真实多步 ReAct 任务在 Anthropic/OpenAI/DeepSeek/Gemini 网关下自动享受缓存降本并精确反映在月配额与账单中。

## R2. 动态 Guardrails 策略中心与输出侧防泄露扫描

- **Decision**:
  - 新增 `backend/app/models/governance.py` 定义三张表（迁移 `0047_guardrails_mfa_and_retention.py`）：
    - `guardrail_policies`：自定义关键词/正则策略（`scope_type`: `global` / `department` / `agent`，`scope_id`，`direction`: `outbound_input` / `outbound_output` / `tool_args`，`pattern_type`: `keyword` / `regex`，`pattern`，`action`: `warn` / `redact` / `block`，`replacement`，`enabled`）。
    - `guardrail_events`：护栏命中审计日志（`run_id`, `user_id`, `policy_id`, `rule_name`, `direction`, `action`, `sample_preview`, `created_at`）。
    - `data_retention_policies`：单行平台生命周期策略表。
  - 正则防 ReDoS：保存自定义 regex 时校验长度 ≤ 300 字符、可编译，且拒绝典型灾难回溯嵌套量词（如 `(a+)+` / `(.+)*`）。
  - 在 `backend/app/core/guardrails.py` 扩展纯函数 `evaluate_policies(text, *, direction, custom_policies, include_builtin=True)`，既供 `runner.py` 执行输入脱敏与**输出侧防泄露扫描（`outbound_output`）**，又供管理员「实时测试」接口直接复用，保证所测即所跑。
- **Rationale**: 纯函数核 + 数据库策略加载解耦，单元测试无需真实数据库即可覆盖全部组合逻辑。

## R3. 零外部依赖 RFC 6238 TOTP MFA

- **Decision**:
  - 使用 Python 标准库 `hmac` + `hashlib` + `base64` + `secrets` + `struct` 实现 `backend/app/core/totp.py`（严格遵循 RFC 4226 / RFC 6238，SHA-1 / 6 位 / 30s 窗口 / ±1 步长容差，生成 `otpauth://totp/...` URI 与 8 个 10 位可读备用恢复码）。
  - 在 `users` 表新增三列：`mfa_enabled`（bool, default false）、`mfa_secret_encrypted`（Text，使用既有 `CredentialCipher` Fernet 密钥环加密存储）、`mfa_backup_codes_hash`（JSON，存 SHA-256 加盐哈希）。
  - `LoginRequest` 新增可选 `totp_code: str | None = None`。开启 MFA 的用户登录若未携带 `totp_code`，先校验密码通过后返回 `403`（`code="MFA_REQUIRED"`），前端 `LoginPage` 展示动态口令输入框引导完成验证；未开启 MFA 的账号登录流程 100% 不变。
- **Rationale**: 零新增第三方包，密钥遵循宪法 Fernet 加密底线，兼容所有主流认证器应用与既有密码登录单测。

## R4. 数据保留归档策略与合规 CSV 导出

- **Decision**:
  - 新增 `backend/app/services/retention_service.py`：
    - 强制安全下限：`step_payload_retention_days >= 7`、`artifact_retention_days >= 7`、`audit_log_retention_days >= 30`。
    - 清理动作：将超期且已完成/失败 Run 的旧 `Step` 冗长 `content` 替换为轻量墓碑 `{"archived": True, "original_type": ..., "archived_at": ...}`，**绝不删除 `Run` 行、绝不修改 `cost_cents`/`cost_micros`**；同步删除超期 `Artifact` 索引行（并最佳努力删 S3 对象）；仅当 `audit_log_retention_days` 到期时清理超期旧审计行。
    - 支持 `dry_run=True` 无副作用预估受影响条数，并接入 Celery Beat 每日 04:00 定时任务（仅当 `auto_cleanup_enabled=True` 时执行）。
  - 复用 053 `sanitize_csv_cell` 实现 `GET /api/v1/admin/audit-logs/export` 与 `GET /api/v1/stats/billing/export` 防公式注入 CSV 导出。
- **Rationale**: 保护财务与合规证据链完整性的同时可控回收数据库/对象存储膨胀。
