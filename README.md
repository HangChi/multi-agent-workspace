# Agent 工作台（Multi-Agent Workspace）

[![CI](https://github.com/HangChi/multi-agent-workspace/actions/workflows/ci.yml/badge.svg)](https://github.com/HangChi/multi-agent-workspace/actions/workflows/ci.yml)

> 拖拽式任务分发 + 多角色 Agent 执行的工作台系统。

把需求写成卡片：拖到**员工卡片**上是转交处理责任（对方在收件箱接收、退回或再转交），
拖到 **Agent/组**上是启动编排执行（状态机推进、逐步调用工具、全程 WebSocket 实时可见，
产出结果与制品）。适合部署在自己的服务器上，团队/个人自用。

---

## 核心能力

| 能力 | 说明 |
|---|---|
| **需求分派（007）** | 需求卡片可拖到员工卡片（或经人员选择器指定）：需求进入对方收件箱（`pending`），对方可接收 / 附原因退回 / 转交同事；全程经手链与站内通知留证 |
| **项目容器（008）** | 项目是需求的业务容器（单人归属）：建需求时可归类，看板按项目筛选；项目可改名（快照同步）/ 归档（只拦新建）/ 删除（需求保留、归属清空） |
| **需求依赖（009）** | 需求间有向「先后」边：前置未完成时拖给 Agent/组被 409 挡下（逐条列出阻塞项），前置终态后通知「可以启动了」；拒绝成环，边可增删 |
| **项目共享（010）** | 项目从单人篮子变成团队工作区：owner 全权 + 成员项目内读写协作；成员可见彼此项目与需求，加人/移出即时生效并有通知 |
| **浏览器走查（011）** | 一条命令用真实 Chromium 跑完 008/009/010 的前端走查清单（15 项逐条 ✅/❌ + 失败截图产物）；首轮抓出的 4 类前端 bug 已由 012/013 全部修掉，s12 终态 **15/15** |
| **拖拽分配** | 需求卡片用 dnd-kit 拖到 Agent 卡或组卡，支持工作流画布直连与落点弹窗选策略，`POST /requests/{id}/assign` 毫秒级受理，重活交给 Celery |
| **七种编排策略** | `direct` 单 Agent · `fan_out` 并行分发 · `pipeline` 顺序串联 · `map_reduce` 并行分治 + 汇聚总结（031）· `router` 能力感知智能选成员 · `graph` 自研有向图编排（支持 7 类条件分支含零 LLM `json_path`、菱形并行汇聚 `join_sources`、节点级 `prompt_appendix`、`on_limit` 优雅收口与循环互评，037）· `supervisor` 主控 Agent 通过 `delegate_to_specialist` 动态委派专家并汇总（支持组级总成本预算与团队共享组） |
| **三层记忆与上下文治理** | 个人长期记忆（`/memories/me`，注入系统提示词前缀）+ 项目长期记忆（决策/事实/避坑与 Run 完成自动沉淀情景摘要）+ 多 Agent 工作流共享黑板（`blackboard_read`/`blackboard_write`）；项目知识库支持全量目录 + 中英文 BM25 / 可选 Embedding RRF 混合分块检索与主动搜索工具 `search_project_knowledge`；长对话支持 65% 预算渐进式摘要压缩与 CJK 加权裁剪 |
| **结构化契约与参数化模板** | Agent 与模板支持 `output_schema` JSON Schema 输出契约（自动提取 `result.structured_output` 驱动工作流 `json_path` 确定性路由）；模板支持 `approval_tools` 与 `variables_schema` / `{{var}}` 实例化变量插值 |
| **多模态与大文件附件** | 支持 ≤20MB 单次表单直传与 ≤200MB S3 分片断点续传、`.docx`/`.xlsx`/`.pdf` 安全文本预览提取（038）；需求附件自动只读挂载至沙箱 `/workspace/inputs/` 并注入文本摘要/视觉多模态内容（029）；已完成运行支持多轮上下文追问与受界制品页内预览（030） |
| **项目知识库与排期甘特** | 项目共享指令与知识库自动注入上下文（033），支持 `maintainer` 协管员与细粒度权限（039）、需求工期估算与项目排期甘特图/工时加权关键路径及带 `dry_run` 配额预检的安全批量启动（039）；需求卡片内置评论讨论流与 `@同事` 通知（034） |
| **多模型网关与内核强隔离** | 管理员可动态配置多模型供应商（Fernet 多版本密钥环加密 + 自定义输入/输出单价 + 运行期瞬时故障自动 Failover + 5 分钟周期探针健康路由，034）；代码沙箱默认注入 `seccomp` 系统调用过滤，支持 `gVisor (runsc)` 运行时、可选 GPU 透传、孤儿资源定期回收与 Playwright 浏览器沙箱镜像（038）；支持高风险工具人工审批门禁（批准后直执免二次 LLM 往返，033）与 HTTP 会话复用 / 可选容器隔离 stdio MCP（032） |
| **多维预算与组织治理** | 单 Agent 成本上限 + 个人/部门子树/项目月度预算双重熔断与账单报表（034）；支持部门负责人自治、跨部门派单负责人审批（`cross_approval`）与严格部门隔离（`isolated`，039） |
| **全渠道外部通知** | 支持通用 Webhook、飞书交互卡片、企业微信、钉钉、Slack Block Kit 原生消息格式（033），以及标准 SMTP 邮件（纯文本+HTML）与多供应商短信（`webhook`/`twilio`/`aliyun`/`tencent`）外部通知通道（036） |
| **开放生态与事件触发（044）** | 可吊销带作用域/独立月配额的开放 API Key（`aw_live_...`、`X-API-Key` / Bearer）；5 种签名校验模式与 `{{payload.xxx}}` 模板映射/幂等去重的入站 Webhook 触发器；飞书/Slack 审批卡片一键「批准/拒绝」直通回调与群聊 `@机器人` 自动建单；Agent/组一键发布为 OpenAI 兼容（`/v1/models` & `/v1/chat/completions` 含 SSE）与标准 A2A（`/.well-known/agent.json` & JSON-RPC `tasks/send\|get\|cancel`）服务，支持反向注册外部 A2A Agent 并自动注入 `call_a2a_agent` 工具参与编排 |
| **评测、时间旅行与瀑布追踪（045）** | 评测数据集与批量回归实验（确定性 `contains`/`not_contains`/`regex`/`json_schema`/`max_cost_cents`/`max_duration_ms` 断言 + 可选 LLM-as-a-Judge + 多实验 A/B 对比矩阵）；Run 结果 👍/👎 人工标注与一键沉淀用例；Agent Prompt/配置自动版本快照与一键回滚；高风险工具审批前改参（Edit-before-Approve）；Step 级时间旅行分叉重放（`POST /runs/{id}/fork`）；LLM 首字延迟 TTFT 采集、多 Agent 层级 Span 瀑布图与零依赖 OpenTelemetry GenAI OTLP 导出 |
| **技能包、持久沙箱与 OpenAPI 扩展（046）** | 符合 `SKILL.md` 规范的 Agent Skills 渐进式加载（启动仅注入轻量发现目录，按需调用 `load_skill`/`read_skill_resource` 读取正文、`scripts/` 与 `references/`）；Agent 可选开启 Run 生命周期持久沙箱会话（跨步复用容器保留 `/workspace` 与依赖，Run 结束强制销毁）；内置一等公民 Playwright 浏览器交互工具 `browser_action`（`goto`/`extract`/`click`/`fill`/`screenshot`）；声明式 OpenAPI 3.x / Swagger 2.0 JSON/YAML 一键导入免代码工具集（SSRF 校验 + Fernet 凭证加密） |
| **RAG 知识库规模化与长期记忆治理（047）** | PostgreSQL 持久化分块与 `pgvector` HNSW 向量索引（无扩展自动降级 JSON 持久化，基于 `content_hash` 增量更新，项目文档上限扩至 200）；跨项目/团队级全局知识库（支持 PDF/Docx/XLSX/Markdown/CSV 上传解析、切片预览、BM25+向量+可选 Reranker 召回命中测试，并可挂载到多个项目或 Agent）；长期记忆写入自动去重合并与矛盾覆盖（`superseded`）、置信度/半衰期衰减治理及 Run 详情「记忆溯源」可视化面板 |
| **BYOA Coding Agent 与 Git/PR 研发协同流（048）** | Agent 支持切换 BYOA 外部运行时（`claude_code` / `codex_cli` / `gemini_cli` / `openhands` / `custom_cli`），在受控隔离沙箱中运行并统一纳入配额、成本、状态机、WebSocket 日志与审计；项目支持绑定 Git 仓库（SSRF 校验 + Fernet 加密 PAT）与隔离 Worktree/分支，自动运行测试并采集 Unified Diff；Run 详情页内置彩色「代码 Diff」视图、审查结论与一键创建 GitHub / GitLab / Gitea PR/MR，并在 `graph` 编排下游 QA 审查节点自动透传上游 Diff 摘要 |
| **安全硬化、LLM Guardrails、DSL 与运维打磨（049）** | `docker-compose.yml` 引入最小权限 `docker-socket-proxy`（`sandbox_ctrl` 内部隔离网）彻底消除 Worker 直挂 `/var/run/docker.sock` 提权面，并开放 Kata / Firecracker 微虚拟机运行时白名单；内置运行时 LLM Guardrails（出站手机号/身份证/API 密钥脱敏、外部网页反 Prompt Injection 隔离包裹、Shell 正则与 Python AST 工具参数级高危命令拦截）；工作流支持单份 YAML/JSON DSL 导入导出、`sub_group_id` 子组引用与画布单节点零成本 Dry-Run 试跑；提供 Kubernetes Helm Chart（含 HPA）、`AdminPage` 全面迁入 TanStack Query、轻量中/英 i18n 与移动端轻量化审批收件箱 `/approvals` |
| **文档解析增强、全页国际化与 E2E 补齐（050）** | 升级零外部重依赖 Office/PDF 解析器（完整支持中文 PDF `ToUnicode CMap` 与 `.pptx` 幻灯片提取）；补齐 044–049 核心页面 Playwright E2E 与视觉回归基线；完成核心页面中/英双语 i18n 词条覆盖 |
| **代码行级审查、并发分支冲突预警与富媒体预览（051）** | Run 详情「代码 Diff」面板支持逐行内联审查评论与一键汇总发回 Agent 二次修复（`apply-followup`）；同项目并发活跃工作分支自动检测重叠修改文件并预警；制品页内预览升级支持 HTML/SVG 零权限沙箱 iframe、离线 Mermaid SVG 图表、PDF 内嵌阅读与浏览器多步截图时间轴回放 |
| **工作台反向 MCP、企微/钉钉双向与知识库源同步（052）** | 将工作台反向暴露为标准 Streamable HTTP JSON-RPC 2.0 MCP Server（`/api/v1/mcp`，8 个核心工作台工具，复用 API Key 作用域/配额/审计，前端提供一键复制客户端配置）；扩展企业微信（SHA-1 验签）与钉钉（HMAC-SHA256 验签）双向审批与 `@机器人` 建单，四平台统一支持 IM 线程内多轮追问/补充回复；全局知识库新增 URL 与已绑定 Git 仓库文档目录外部同步源（SSRF 防护、`content_hash` 增量更新与 Celery Beat 每小时定时扫描） |
| **确定性图节点、批量跑数与周期巡检心跳（053）** | 有向图编排新增三类零 LLM 确定性节点（受 SSRF 护栏保护的 `http` 调用节点、支持模板/JSON 抽取/隔离 Docker 沙箱脚本的 `transform` 数据转换节点、复用 `needs_input` 与结构化决策路由的 `approval` 人工审批门禁节点）；新增批量任务运行器 `/settings/batches`（上传 `.csv`/`.xlsx`、模板预览、1–10 受控并发波次派发、配额熔断、失败重试、取消与防公式注入 CSV 导出）；定时调度新增「周期巡检心跳（Heartbeat）」模式（零成本探查阻塞需求/失败运行/超期审批/并发分支冲突，健康静默 `ok_silent` 零建单零消耗，异常自动建单派发并通知） |
| **Prompt Caching、动态护栏、TOTP MFA 与数据保留治理（054）** | 自动为兼容模型长系统前缀注入提示词缓存断点（不兼容网关自动剥离降级），跨 OpenAI/Anthropic/DeepSeek/Gemini 精准核算 `cached_tokens` 折扣与节省费用并汇总至账单报表；升级动态安全护栏策略中心（按全局/部门/Agent 作用域配置关键词与防 ReDoS 正则，支持输入/输出防泄露/工具参数三方向分级告警/脱敏/拦截、实时试测与命中审计）；新增零外部依赖 RFC 6238 TOTP 两步验证（Fernet 加密密钥 + 8 个一次性备用恢复码）、可配置数据保留归档清理（试运行预览 + 每日定时裁剪，严守账单与合规审计链）及防公式注入审计/账单 CSV 一键导出 |
| **Kubernetes 原生沙箱与生产 Helm 加固（055）** | 新增零 `docker.sock` 依赖的 Kubernetes 原生短命 Pod 沙箱执行器（`SBX_BACKEND=kubernetes`，强制 `runAsNonRoot`/`readOnlyRootFilesystem`/`automountServiceAccountToken=false`/`drop ALL` 与 `gVisor`/`Kata` `RuntimeClass` 白名单，支持 OOM/超时/取消精准分类与按托管标签定期回收孤儿 Pod/ConfigMap）；升级生产级 Helm Chart 至 `0.55.0`，补齐 `pre-install,pre-upgrade` 数据库迁移 Job、Worker 最小权限 RBAC、沙箱零信任 `NetworkPolicy`（严封私网与 `169.254.169.254` 云元数据）、`PodDisruptionBudget`、`ServiceMonitor` 与可选 KEDA 队列深度扩缩容 |
| **Harness 演进与生产级工具套件** | ReAct 引擎引入可插拔 `HarnessMiddleware` 生命周期管线（内置 `DoomLoopMiddleware` 死循环拦截、`VerificationGateMiddleware` 交付校验与 Worker 崩溃检查点恢复）、模型自适应上下文预算与缓存友好两阶段压缩、声明式并行工具/专家委派与 JSON Schema 预校验；新增一等公民结构化人机交互工具 `ask_user`（含后端校验、WS 实时推送与前端交互卡片）、只读 SQL 防火墙查询工具 `sql_query`（表白名单 + 敏感列脱敏）、限流通知工具 `send_notification`、路径囚笼细粒度文件工具（`list`/`read`/`grep`/`edit`）、多步 `browser_action` 会话序列与 5 家原生 `web_search` 适配器（Tavily/Brave/Serper/Bocha/SearXNG）；评测升级支持 `full_agent` 端到端轨迹断言与 `pass@k` 异步实验 |
| **LLM 韧性、安全硬化与高并发架构** | LLM 网关内置滑动窗口熔断器、跨模型自动降级、确定性工具排序/滚动 Prompt 缓存断点及 Run 中止时的流式上游即时 `aclose` 中断；RAG 升级为 PostgreSQL `tsvector`/`pg_trgm` GIN 索引与无界 DB 下推混合 RRF 检索；安全层新增一次性作用域 Redis WS Ticket 认证、抗 Unicode/同形字/编码/AST 拆分绕过的 Guardrails 硬化、Fernet 密钥环状态巡检与全库凭证重加密管理 API、以及涵盖 Webhook/投递/外部调用日志的保留期清理；高并发层落地纯 ASGI 请求上下文中间件、Redis 进程级 Pub/Sub 多路复用、配额/看板 Redis 缓存、Celery `system` 隔离队列与 Nginx upstream keepalive |
| **ReAct 执行引擎** | 自研状态机 + 工具循环：LLM 推理 → 工具调用 → 结果回填 → 直到出最终答案；每步落库，可展开查看输入输出 |
| **实时反馈** | WebSocket 推送状态流转、分步流式输出、评论讨论与成本累计；支持心跳保活与终态自动关闭 |
| **人工介入** | Agent 需要补充信息或触发高风险工具门禁时进入 `needs_input`，用户回复或批准后继续执行 |
| **可观测** | 请求级 `request_id` 贯穿 API 与 Worker，生产环境结构化 JSON 日志 + 字段自动脱敏 |
| **安全与账号治理（035）** | 三角色 RBAC（admin/member/viewer，全局 `viewer` 对齐为共享项目与看板只读协作者）、自助改密与 `token_version` 会话即时吊销、管理后台用户状态/角色/个人月配额覆盖/临时密码重置、可配置标准 OIDC 企业单点登录、资源归属校验、敏感操作审计日志、生产环境弱密钥启动熔断 |

## 页面

| 路由 | 页面 | 内容 |
|---|---|---|
| `/` | 看板 | 需求按状态分列（含「待接收/已接收」）、拖拽源、员工卡与 Agent/组作为投放目标；「与我相关 / 我创建的」范围切换 + 按项目筛选（含未归属） |
| `/projects` | 项目管理 | 项目列表（我的/共享的）/ 新建 / 行内改名 / 归档切换 / 删除 / 排期甘特与安全批量启动（039）/ 成员与协管员细粒度权限管理（owner/maintainer） |
| 需求卡片 | — | 项目徽章 + 未完成前置徽章（hover 逐条标题）；被挡住时拖拽分配被 409 挡下 |
| `/dashboard` | 仪表盘 | 运行中/排队数、今日完成与失败、7 日成功率与成本趋势 |
| `/agents` | Agent 管理 | 名称、描述、系统提示词、模型、温度、最大步数、工具集、成本上限；「从模板创建」一键预填，「克隆」复制配置，「存为模板」沉淀配置 |
| `/groups` | Agent 组 | 成员增删排序（含角色标签与提示词追加）+ 七种路由策略（含 `supervisor` 主控委派与 `graph` 可视化有向图拓扑编辑器）+ 组级预算上限与团队共享切换 |
| `/runs/:runId` | 运行详情 | 状态时间线（含 `waiting_approval` 待审批态）、分步日志、工作流共享黑板面板、成本、制品下载、取消/重试/回复/追问 |
| `/settings` | 设置 | 低频配置的统一入口：通用（外观/账号/个人长期记忆管理/自助改密/系统）、通知渠道、定时调度、工具市场、邀请与准入、组织架构、安全与审计 |
| `/settings/templates` | Agent 模板 | 内置（只读）+ 我的（可改）+ **团队共享**（可用不可改）；每张模板可「历史 / 共享」（版本列表 + 回滚 + 共享开关 + 导出 JSON），支持导入 JSON（023，已整合至 `/agents?tab=templates`） |
| `/settings/schedules` | 定时调度 | cron 周期建单与长期岗周期巡检心跳（健康静默 / 异常建单派发），含触发历史与错过记录（004/053，仅 member/admin） |
| `/settings/batches` | 批量任务 | 上传 CSV / Excel 表格按行并发派发 Agent 或组、实时进度追踪、失败重试与防公式注入 CSV 汇总导出（053，仅 member/admin） |
| `/settings/marketplace` | 工具市场 | 外部 MCP 工具的发布列表与我的安装（003，仅 member/admin） |
| `/settings/integrations` | 开放集成 | 开放 API Key、入站 Webhook 触发器、飞书/Slack/企业微信/钉钉双向机器人、工作台反向 MCP Server 接入卡片与 OpenAI/A2A 服务发布及外部 A2A Agent 管理（044/052，仅 member/admin） |
| `/settings/evals` | 评测调优 | 回归评测数据集、确定性断言与 LLM 裁判批量实验、多模型/多提示词 A/B 对比矩阵（045，仅 member/admin） |
| `/settings/skills` | 技能与扩展 | `SKILL.md` 渐进式技能包（含 `scripts/` 与 `references/`）管理与声明式 OpenAPI / Swagger 一键导工具（046，仅 member/admin） |
| `/settings/knowledge` | 全局知识库 | 跨项目/团队级持久化分块知识库、PDF/Docx/PPTX/MD/Excel 上传解析、外部 URL/Git 文档目录增量同步源、切片预览、Hit Testing 召回测试与项目/Agent 挂载（047/050/052，仅 member/admin） |
| `/approvals` | 移动审批收件箱 | 移动端轻量化待审批 Run 收件箱，支持高危工具一键批准/拒绝与深链直达（049，仅 member/admin） |
| `/settings/invite-requests` | 邀请与准入 | 成员提交邀请码申请并查看结果；admin 统一管理邀请码发放/吊销、部门名额统计与待审批队列（022/027） |
| `/settings/notifications` | 通知渠道 | Webhook、飞书/企微/钉钉/Slack 卡片及邮件（SMTP）/ 短信（SMS）通道：事件订阅 / 启用停用 / 最近投递 / 发送测试 / 重置签名密钥（018/033/036） |
| `/settings/organization` | 组织架构 | 部门树（负责人 + 治理模式 + 部门月预算）/ 跨部门派单审批队列 / 三档分派范围 / 人员归属（管理员与部门负责人自治，020/034/039） |
| `/settings/admin` | 安全与审计 | 七大治理页签：操作审计日志 / 用户与配额（角色、停用踢下线、个人月配额覆盖、临时密码重置，035）/ 外部 MCP 管控 / 出站网络策略 / 多模型供应商 / 动态安全护栏（054）/ 合规与数据保留导出（054）（均仅 admin） |

> 2026-11-18 起导航收敛：顶栏横栏只放看板、仪表盘、Agent、Agent 组四个业务入口，
> 模板/调度/工具市场/管理后台收进右上角「个人菜单」（头像下拉）里的设置分组。
> 旧地址（`/agent-templates`、`/schedules`、`/marketplace`、`/admin`）自动 301
> 到对应新地址，书签与外部链接不受影响。
>
> **快捷键**：`⌘K` / `Ctrl+K` 打开命令面板，可跳转页面、搜索 Agent / 组 / 需求，
> 以及执行「新建需求 / 新建 Agent / 切换主题」。顶栏的搜索框是同一个入口。

---

## 快速开始

### A. 全栈 Docker（推荐）

```bash
cp deploy/.env.example deploy/.env    # 生产必改 JWT_SECRET / INVITE_CODE / LLM_API_KEY
docker compose -p aw -f deploy/docker-compose.yml up -d --build
```

打开 <http://localhost:8080>。

> 项目名必须固定为 `aw`，容器名是 `aw-*`；不加 `-p aw` 会按目录名推导项目名导致容器名冲突。
> `.env` 必须放在 `deploy/` 下。

**没有真实 LLM 密钥也能跑通全链路**：改用 `--profile mock` 拉起内置 Mock 网关，并把
`deploy/.env` 的 `LLM_BASE_URL` 设为 `http://llm-gateway:4000`。

```bash
docker compose -p aw -f deploy/docker-compose.yml --profile mock up -d --build
```

### B. 本地开发（前后端热更新）

```bash
# 1. 只起基础设施
docker compose -p aw -f deploy/docker-compose.yml up -d postgres redis minio

# 2. 后端（Python 3.12+）
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
alembic upgrade head
uvicorn app.main:app --reload --port 8000

# 3. 前端（Node 22+）
cd frontend
npm install
npm run dev        # http://127.0.0.1:5173，/api 与 /ws 代理到 127.0.0.1:8000
```

### C. 创建第一个管理员

系统没有开放注册，必须凭邀请码。首个 admin 用脚本创建：

```bash
cd backend
python scripts/bootstrap.py \
  --email admin@example.com --password 'StrongPassw0rd!' \
  --invite-code ADMIN-CODE-123 --invite-role member --invite-max-uses 10
```

脚本会建/更新 admin 用户，并生成一个 `member` 角色的邀请码，供其他成员注册。API 文档见
<http://localhost:8000/docs>（FastAPI 自动生成 OpenAPI）。

**注入内置 Agent 模板**（幂等，可重复执行；模型取当前的 `LLM_MODEL`）：

```bash
cd backend
.venv/bin/python scripts/seed_agent_templates.py            # 实跑
.venv/bin/python scripts/seed_agent_templates.py --dry-run  # 只看会插入什么
```

换 LLM 端点后重跑一次即可把内置模板的模型改成新端点的模型；已存在的同名模板会被跳过。

---

## 架构

```mermaid
flowchart TB
    subgraph Web["前端 React SPA（nginx 托管）"]
        Board["看板 / 拖拽"]
        Run["运行详情 / WS"]
    end

    subgraph API["API 层 FastAPI（uvicorn）"]
        Auth["认证 + RBAC"]
        CRUD["Agent / 组 / 需求 / Run"]
        WS["WebSocket 推送"]
    end

    subgraph Engine["执行引擎 Celery"]
        Orch["编排器：状态机 + 策略"]
        React["ReAct 循环 + 工具"]
        Beat["Beat：僵尸 Run 回收 + 调度扫描"]
    end

    subgraph Infra["基础设施"]
        PG[("PostgreSQL 16")]
        RD[("Redis 7")]
        S3[("MinIO")]
    end

    LLM["LiteLLM 网关"]

    Board --> Auth --> CRUD
    CRUD -->|入队| Orch
    Orch --> React --> LLM
    React --> RD
    CRUD --> PG
    React --> S3
    Engine -->|Pub/Sub 事件| WS --> Run
    Beat --> PG
```

**分层取舍**：API 层只做校验 + 写入 + 入队 + 发事件，保证分配接口快速返回；重活全在 Worker。
Redis 同时承担队列、事件 Pub/Sub、分布式锁与 refresh token 存储。详见
[docs/architecture.md](docs/architecture.md)。

### 执行状态机

```
created → assigned → queued → running → completed
                                  ├──→ failed ──→ retry（手动，成本不清零）
                                  ├──→ retrying ──→ running（006 自动重试到点）
                                  │      └──→ failed（次数耗尽）
                                  ├──→ needs_input ──→ running
                                  └──→ cancelled / timeout
```

`completed` 是终态，不允许回退到 `running`；重复执行由 Redis 锁 + `run_id` 唯一约束拦住。

### 需求状态机（007）

```
created ──拖到员工──▶ pending ──员工接收──▶ accepted ──拖到 Agent/组──▶ running → 终态
   ▲                     │                    │
   └──────退回（原因必填）─┴────────────────────┘         （running 及以后拒收一切分派类操作）
```

`pending` 上再次拖人 = 转交（经手链记 `reassign`）；每次分派/转交/接收/退回都落
`request_dispatches` 不可变历史 + 站内通知 + 审计。成本与月配额恒记需求创建者
（不随经手人改记）。

### 编排策略

| 策略 | 语义 | 产物 |
|---|---|---|
| `direct` | 直接指定单个 Agent | 1 个 Run |
| `fan_out` | 组内成员并行执行同一需求 | 父 Run + N 个子 Run |
| `pipeline` | 按 `position` 顺序串联，前一段产出作为后一段输入 | 父 Run + N 个顺序子 Run（`runs.sequence` 排序） |
| `map_reduce` | 前 N-1 个成员并行分治，全员完成后最后 1 个成员汇聚总结（031） | 父 Run + N-1 个并行 Map 子 Run + 1 个 Reduce 汇聚子 Run |
| `router` | LLM 按需求内容选最合适的成员 | 父 Run 自执行，决策写入 `result.routing`，路由成本计入 Run |
| `graph` | 自研轻量有向图编排：支持 `always`/`contains`/`not_contains`/`regex`/`json_path`/`llm_judge`/`otherwise` 7 类条件边、`join_mode=any\|all` + `join_sources` 并行汇聚、节点级 `prompt_appendix` 与 `on_limit=fail\|complete_with_last` 熔断策略（037） | 父 Run（持状态快照）+ 按波次动态派生的节点子 Run |
| `supervisor` | 主控 Agent 根据任务复杂度通过 `delegate_to_specialist` 工具动态委派组内专家（支持组级 `max_total_cost_cents` 汇总熔断与共享黑板协同） | 主控 Run + 按需派生的专家子 Run（成本自动汇总） |

`pipeline` 只入队第一阶段，父 Run 不直接入队（否则会立刻"完成"）；某段失败会取消剩余段并把父 Run 标 failed。
`router` 解析或调用失败时全部降级到第一个成员，不会让需求卡死。

---

## 目录结构

```
backend/
  app/
    api/v1/         # 路由：auth/agents/agent-templates/groups/schedules/marketplace/external-tool-*/requests/runs/ws/stats/admin
    core/           # 配置、DB、JWT、token 存储、日志、审计
    models/         # SQLAlchemy 模型
    schemas/        # Pydantic v2 模型
    services/       # 业务逻辑：分配、配额、统计、调度、模板、沙箱、僵尸回收
    orchestrator/   # state_machine / strategies / runner / router
    executors/      # 工具执行器：calculate / read_url / web_search / run_python / run_shell / mcp
    tasks/          # Celery 任务与 Beat 调度
  alembic/          # 数据库迁移
  tests/            # unit + integration
  scripts/          # bootstrap 引导脚本 + seed_agent_templates 内置模板注入
frontend/
  src/
    api/            # axios 客户端 + 全部端点封装
    components/     # ui 基础组件 / board / agent / run / layout
    pages/          # 看板 / 仪表盘 / Agent / 模板 / 组 / 调度 / 市场 / 运行详情 / 管理
    stores/         # Zustand：auth / theme / board
    hooks/          # useAuth / useRequests / useRunSocket
deploy/             # docker-compose / Caddyfile / .env.example / mock-llm / verify
docs/               # 架构文档（入口见 docs/README.md）
specs/              # Spec Kit 规格（001–055，SDD + TDD 工作流）
```

---

## API 概览

所有接口前缀 `/api/v1`，除注册/登录外均需 `Authorization: Bearer <access_token>`。

```
POST   /auth/register                      邀请码注册（自动登录）
POST   /auth/login                         邮箱 + 密码 → access + refresh
POST   /auth/refresh                       refresh 轮换（带宽限期）
POST   /auth/logout                        登出（撤销 refresh 并清 cookie）
GET    /auth/me                            当前用户
POST   /auth/password                      035：自助修改密码（吊销旧会话并签发新凭证）
GET    /auth/sso/config                    035：查询标准 OIDC 单点登录启用状态与名称
GET    /auth/sso/authorize                 035：发起标准 OIDC 授权（PKCE S256 + 一次性 state）
POST   /auth/sso/callback                  035：消费 OIDC 回调并签发平台凭证

GET|POST      /agents                      列表（?status=&q=）/ 创建
PATCH|DELETE  /agents/{id}                 编辑 / 删除（被组引用时 409，只能归档）
POST          /agents/{id}/archive         归档
POST          /agents/from-template/{tid}  从模板创建（模板值打底 + 请求体覆盖）
POST          /agents/{id}/clone           一键克隆（拷配置，不带运行历史与授权）
POST          /agents/{id}/save-as-template  把 Agent 快照成模板

GET           /agent-templates             模板列表（内置 + 自己的，?scope=&q=）
GET           /agent-templates/{id}        模板详情
PATCH|DELETE  /agent-templates/{id}        编辑 / 删除自己的（内置 403）

GET           /tools                       工具目录（启用态由 002 治理）

GET|POST      /schedules                   调度规则列表 / 创建
POST          /schedules/preview           周期表达式预览（下次触发时刻）
GET           /schedules/{id}              规则详情
PATCH|DELETE  /schedules/{id}              编辑 / 删除
GET           /schedules/{id}/triggers     触发历史（?result= 过滤）

GET           /marketplace/tools            外部工具市场列表（?category=&q=）
GET           /marketplace/tools/{lid}     市场工具详情
POST          /marketplace/tools/{lid}/install   安装
POST          /marketplace/tools/{lid}/pause     暂停
POST          /marketplace/tools/{lid}/resume    恢复
POST          /marketplace/tools/{lid}/revoke    撤销
GET           /marketplace/installations   我的安装
POST          /marketplace/installations/{iid}/upgrade   升级安装

GET|POST      /groups                      Agent 组
PATCH|DELETE  /groups/{id}
POST          /groups/{id}/members         添加成员
PATCH         /groups/{id}/members         批量改顺序
DELETE        /groups/{id}/members/{aid}   移除成员

POST|GET      /external-tool-servers       外部 MCP 服务器注册 / 列表
GET|PATCH     /external-tool-servers/{id}  详情 / 编辑
POST          /external-tool-servers/{id}/validate          连通性校验
POST          /external-tool-servers/{id}/credentials/rotate  凭证轮换
POST          /external-tool-servers/{id}/tools/{vid}/approve  审批工具版本
POST          /external-tool-servers/{id}/tools/{vid}/reject   拒绝工具版本
POST|GET      /agents/{id}/external-tool-grants              授权 / 列表
DELETE        /agents/{id}/external-tool-grants/{gid}        撤销授权
GET|POST      /agents/{id}/egress-rules                     出站规则列表 / 新增
DELETE        /agents/{id}/egress-rules/{rid}               删除出站规则
GET           /external-tools/observability                 调用观测（管理员）

GET|POST      /admin/egress-blacklist                       全局黑名单（仅 admin）
DELETE        /admin/egress-blacklist/{domain}              移除黑名单条目
GET           /admin/egress-accesses                        出站访问查询（仅 admin）
GET           /admin/users                                  035：全站用户列表与当月用量/配额（仅 admin）
PATCH         /admin/users/{id}                             035：修改用户角色/状态/个人月配额/部门（仅 admin）
POST          /admin/users/{id}/reset-password              035：重置成员临时密码并踢下线（仅 admin）
GET|POST      /llm-providers                                034：多模型供应商列表 / 注册（仅 admin）
POST          /llm-providers/{id}/probe                     034：模型供应商连通性探针（仅 admin）

GET|POST      /requests                    看板列表（?scope=relevant|mine&status=&q=&priority=&page=）/ 创建
POST          /requests/batch-start        039：安全批量启动（支持 dry_run 预检、依赖阻塞跳过与严格预算余量保护）
GET           /requests/{id}               详情（含分派指针 assignee_* 与经手链 dispatch_history）
POST          /requests/{id}/attachments   单次附件上传（POST Policy 预签名，≤20MB）
POST          /requests/{id}/attachments/multipart/init|complete|abort  038：≤200MB 大文件 S3 分片断点续传
GET           /requests/{id}/attachments/preview  038：附件安全文本提取预览（.docx/.xlsx/.pdf/文本）
POST          /requests/{id}/assign        拖拽落点：{assignee_type: user|agent|group, assignee_id, strategy?, note?}
                                             拖 user = 转交责任（目标部门 cross_approval 时生成待审批单）；拖 agent/group = 建 Run 执行
PATCH         /requests/{id}               008/039：编辑需求（含工期排期字段；改 project_id 支持创建者/项目 owner/授权协管成员）
POST          /requests/{id}/dependencies  009：加依赖边（自依赖 400/重复 409/成环 409）
GET           /requests/{id}/dependencies  009：我依赖谁（带标题与状态）
DELETE        /requests/{id}/dependencies/{dependency_id}  009：删边
GET           /requests/{id}/dependents    009：谁依赖我（反向视图）
POST          /requests/{id}/accept        007：接收分派来的需求（pending → accepted）
POST          /requests/{id}/reject        007：退回（pending|accepted → created，reason 必填 1..2000）

GET           /projects                   008：我的项目（?scope=mine|relevant）+ 每项需求计数 + 成员数
GET           /projects/{id}/schedule     039：项目排期甘特时间轴与工时加权关键路径
POST          /projects/{id}/members      010/039：加成员（支持 maintainer/editor/viewer 与 permissions 覆盖）
GET           /projects/{id}/members      010/039：成员列表（含 owner 标记与生效细粒度权限）
PATCH         /projects/{id}/members/{user_id}   039：调整成员角色或细粒度协作权限
DELETE        /projects/{id}/members/{user_id}  010/039：移除成员（owner 或协管员）
GET           /departments/approvals             039：跨部门派单审批列表
POST          /departments/approvals/{id}/decide 039：部门负责人或管理员批准/驳回跨部门派单
POST          /projects                   008：建项目（同用户名下唯一，含归档也占名字）
PATCH         /projects/{id}              008：改名（同步需求快照）/ 归档 / 恢复
DELETE        /projects/{id}              008：删除（需求保留、归属清空；审计记 request_count）
GET           /users/options               007：在职用户最小投影（分派选人；viewer 403）
GET           /notifications               007：我的通知（?unread_only=）
GET           /notifications/unread-count  007：未读数（铃铛轮询目标，≤30s）
POST          /notifications/read          007：批量已读（ids 缺省 = 全部）

GET|POST      /memories/me                 个人长期记忆列表 / 新增
PATCH|DELETE  /memories/me/{id}            编辑 / 删除个人长期记忆
GET|POST      /projects/{id}/memories      项目长期记忆列表 / 新增
DELETE        /projects/{id}/memories/{mid} 删除项目长期记忆
GET           /runs/{id}/shared-state      工作流共享黑板键值列表

GET           /runs/{id}                   详情（状态、步骤、成本、错误）
POST          /runs/{id}/cancel            取消
POST          /runs/{id}/retry             重试
POST          /runs/{id}/approve           033：高风险工具人工审批（approve / reject）
POST          /runs/{id}/reply             补充信息后继续
POST          /runs/{id}/followup          030：已完成运行多轮追问
GET           /runs/{id}/artifacts/{aid}   制品下载（302 → 预签名 URL）

WS            /ws/runs/{id}?token=...      实时状态 + 分步日志 + 成本
WS            /ws/requests/{id}?token=...   007：分派类状态变更（仅创建者/当前接收人/项目参与者可订阅）
GET           /stats/overview              仪表盘聚合（运行中/排队/今日完成失败/7 日成功率与成本）
GET           /stats/billing               034：按项目/部门子树/模型月度账单报表
GET           /audit-logs                  审计日志（仅 admin，支持分页与筛选）
GET           /health, /health/ready       存活 / 就绪探针
```

**认证细节**：access token 默认 30 分钟（内嵌 `token_version`），refresh 一次性消费（真轮换，旧 token 立即失效）；
`REFRESH_GRACE_SECONDS` 给多标签页并发刷新留宽限期，避免互相踢下线；改密、管理员重置密码或停用账号会立即使全部旧 access/refresh 凭证失效。

> 以上是概览。完整的请求/响应 schema、错误码与边界语义在各特性的
> `specs/NNN-*/`（001–039 三十九份），运行时以 `/docs` 的 OpenAPI 为准。

### 内置工具

Agent 可挂载的工具由执行器注册表提供，当前实现 5 个：

| 工具 | 说明 |
|---|---|
| `web_search` | 联网搜索，需配置 `SEARCH_API_URL` / `SEARCH_API_KEY`，未配置时返回可读降级结果 |
| `read_url` | 抓取网页正文，带 SSRF 防护：私网 IP 拦截、重定向逐跳校验、2MB 上限 |
| `calculate` | 四则运算，AST 白名单求值（禁 `eval`，限制幂指数防计算爆炸） |
| `run_python` | Docker 一次性容器内跑 Python：超时、取消、资源限制、输出截断、制品回收 |
| `run_shell` | 同上，跑 shell 命令；两者共用沙箱边界（002） |
| `browser_action` | 隔离 Playwright 浏览器沙箱工具（`goto`/`extract`/`click`/`fill`/`screenshot`，截图自动回收制品，046） |

另有**外部 MCP 工具**（003）：由管理员注册服务器、审批工具版本，成员按 Agent 授权后使用，
与内置工具走同一条执行循环，但凭证在服务端保管、调用全程留证。

---

## 配置

全部配置走环境变量，`deploy/.env.example` 是完整清单。关键项：

| 变量 | 默认 | 说明 |
|---|---|---|
| `APP_ENV` | `development` | 设为 `production` 时启动强校验 `JWT_SECRET`(≥32) 与 `INVITE_CODE`(≥12)，弱密钥直接拒绝启动 |
| `DATABASE_URL` | `postgresql+asyncpg://...` | PostgreSQL 连接串 |
| `REDIS_URL` / `CELERY_BROKER_URL` / `CELERY_RESULT_BACKEND` | `redis://localhost:6379/{0,1,2}` | 缓存/队列/结果后端分库 |
| `JWT_SECRET` | — | 生产必改 |
| `JWT_ACCESS_TTL_MINUTES` | `30` | access token 时长 |
| `JWT_REFRESH_TTL_DAYS` | `7` | refresh token 时长 |
| `REFRESH_GRACE_SECONDS` | `30` | refresh 宽限期，`0` = 严格一次性 |
| `INVITE_CODE` | — | 首个管理员邀请码 |
| `LLM_API_KEY` / `LLM_MODEL` / `LLM_BASE_URL` | `gpt-4o-mini` / OpenAI | 走 LiteLLM 网关，任意 OpenAI 兼容端点 |
| `LLM_MAX_CONTEXT_CHARS` | `48000` | 上下文预算（等效字符，CJK 按 2.5x 计权） |
| `LLM_COMPACTION_ENABLED` / `LLM_COMPACTION_RATIO` | `true` / `0.65` | 达到上下文预算 65% 时自动摘要压缩早期交互（失败降级硬裁剪） |
| `EMBEDDING_MODEL` / `EMBEDDING_API_BASE` / `EMBEDDING_API_KEY` | 留空 | 可选语义向量模型；配置后启用 Embedding + BM25 RRF 混合检索 |
| `MCP_CREDENTIAL_KEYRING` | 留空 | 可选多版本密钥环（`v2:key2,v1:key1`）用于平滑轮换加密凭证 |
| `MCP_STDIO_SANDBOX_ENABLED` / `MCP_STDIO_SANDBOX_IMAGE` | `false` / `aw-sandbox-python:3.12` | 可选将 stdio MCP 子进程隔离在只读无特权 Docker 容器中运行 |
| `MINIO_*` | `localhost:9000` | 附件与制品存储（S3 兼容） |
| `MONTHLY_QUOTA_CENTS` | `1000000` | 每用户月成本上限（分），用尽后新分配返回 429 |
| `CORS_ORIGINS` | `http://localhost:5173` | 本地开发前端地址 |
| `RUN_MAX_ATTEMPTS` | `3` | 总尝试次数（含首次）；设为 1 等于关闭自动重试 |
| `RUN_RETRY_BASE_SECONDS` | `2` | 重试退避基准（秒，full jitter 后实际值在 `[0, 基准]`） |
| `RUN_RETRY_CAP_SECONDS` | `60` | 退避封顶（秒） |

---

## 测试与质量门禁

当前套件规模：后端 **2003 个用例**（unit + integration，真实 PostgreSQL 16）、
前端 **143 例 / 26 文件**、浏览器走查 **15 项**（`deploy/verify/s12_browser_walkthrough.py`，
真实 Chromium）。CI（[.github/workflows/ci.yml](.github/workflows/ci.yml)）在每次
push / PR 跑以下流水线：

- **后端**：`ruff check` → `ruff format --check` → `mypy app` → `alembic upgrade head`
  （空库可达性）→ `pytest --cov`（带覆盖率门禁）
  （Postgres 16 + Redis 7 service，MinIO 用 `docker run` 起，因为 service 不允许自定义启动命令）。
  **跑两个版本**：`3.12`（requires-python 下限，也是最严格的一档）与 `3.15`
  （镜像实际运行的版本）。lint / mypy / 迁移只在 3.12 跑（与解释器无关），
  测试两边都跑；3.15 允许 `--reruns 2` 过滤已知的时序敏感用例，3.12 不给重试。
- **前端**：`eslint` → `prettier --check` → `tsc --noEmit` → `vitest run` → `vite build`
  （并断言 CSS 产物 > 5KB，专防 PostCSS/Tailwind 配置丢失导致整站零样式回归）。
  同样跑 `node 22` 与 `26`（后者是镜像 build 阶段的版本）。
- **镜像**：`docker build backend` → 起容器 → 容器内自请求 `/openapi.json` 探活 → 断言非 root
  → **镜像内导入全部模块**（用镜像真实安装的那套依赖做冒烟，与矩阵的 pip 依赖互补）

三道门禁解决的是同一类问题：**代码没问题、但交付物坏了**。

- `ruff format --check` / `prettier --check`：没有它，格式会随各自编辑器的保存钩子漂移，
  最终每次 diff 都夹带无关改动。`ruff check` 只看语义，不管排版，两者必须都有。
- 覆盖率门禁（阈值 `fail_under = 85` 在 `backend/.coveragerc`；pytest.ini 不读
  `[coverage:*]` 段，写在那里等于没写）：没有它，删测试不会有任何反馈，
  覆盖率只会单向下降。
- 镜像构建 + 启动探活：没有它，`Dockerfile` 可以长期失修而 CI 全绿 ——
  依赖清单改了忘同步 lock、基础镜像 tag 消失，都要拖到部署当天才发现。
  **这不是假设**：2026-11-20 加了 `[sentry]` extra 却没跑 `uv lock`，
  `uv sync --locked` 直接拒绝构建，image 与 002/003 验收一起红。
  同理，lint 工具用 `>=` 会让补丁版本（ruff 0.17.5→0.17.6）改变规则，
  造成「本地绿、CI 红」—— 因此 `ruff` / `mypy` 在 `pyproject.toml` 里钉了精确版本。

本地等价命令：

```bash
# 后端（测试库需先建：createdb agent_workbench_test）
cd backend
DATABASE_URL="postgresql+asyncpg://aw:<密码>@127.0.0.1:5432/agent_workbench_test" python -m pytest -q
python -m ruff check app tests && python -m ruff format --check . && python -m mypy app

# 前端
cd frontend && npm run lint && npm run format:check && npm run typecheck && npm test && npm run build

# 镜像（可选，验证 Dockerfile 仍可用）
docker build -t aw-backend:local backend
```

> pytest 必须显式传 `DATABASE_URL` 指向 `_test` 库，否则 conftest 会回落到代码内默认口令。
>
> 格式化修复用 `ruff format .` 与 `npm run format`；只用 `--check` 看是否干净。

### 真实栈端到端验证

`deploy/verify/` 下的脚本跑在真实容器栈上，与进程内集成测试互补：

```bash
backend/.venv/bin/python deploy/verify/s1_s4_scenarios.py --base http://localhost:8080
backend/.venv/bin/python deploy/verify/s5_scenarios.py    --base http://localhost:8080 --invite <INVITE>
backend/.venv/bin/python deploy/verify/strategy_scenarios.py --base http://localhost:8080 --invite <INVITE>
backend/.venv/bin/python deploy/verify/s6_agent_templates.py --base http://localhost:8080 --invite <INVITE>
backend/.venv/bin/python deploy/verify/s8_request_dispatch.py --base http://localhost:8080 --invite <INVITE>
backend/.venv/bin/python deploy/verify/s12_browser_walkthrough.py --base http://localhost:8080 --invite <INVITE> [--viewer-invite <INVITE>]
# 验收跑完清一把攒下的测试账号（dry-run 默认，--execute 才删；先备份！）
backend/.venv/bin/python deploy/verify/cleanup_test_data.py --execute
node deploy/verify/ui_s4_s5.cjs    # 真实浏览器：拖拽 + 实时日志（需 playwright）
```

各脚本覆盖的场景与实测记录在对应特性的 `quickstart.md` 里：
[s1–s4](specs/001-core-workflow/quickstart.md) ·
[s5 域名/出网](specs/002-sandboxed-tools/quickstart.md) ·
[003 外部工具](specs/003-mcp-tool-market/quickstart.md) ·
[005 模板与克隆](specs/005-agent-templates/quickstart.md) ·
[007 分派收件箱](specs/007-request-dispatch/quickstart.md) ·
[008 项目容器](specs/008-project-entity/quickstart.md) ·
[009 需求依赖](specs/009-request-dependency/quickstart.md) ·
[010 项目共享](specs/010-project-sharing/quickstart.md) ·
[011 浏览器走查](specs/011-browser-walkthrough/quickstart.md)。

已记录的关键实测数据：分配受理 12ms、WS 推送滞后 0.25s 内、20 并发全量完成 1.71s、
失败重试成功率 5/5；压测 100 并发 818 req/s、200 并发 0 错误（P95 受 2 vCPU 开发机限制）。

---

## 部署

单机 Docker Compose 即可。服务清单、生产注意、HTTPS 入口、日志排查、数据备份与升级流程见
[deploy/README.md](deploy/README.md)，要点：

- 宿主只映射 `frontend` 端口，`api` 完全不暴露；postgres/redis/minio 绑 `127.0.0.1`
- `migrate` 服务每次 `up` 先跑 `alembic upgrade head`，其余服务等它就绪
- 每个服务都设了 CPU/内存上限与日志轮转（10MB × 3）
- 需要公网 HTTPS 时用 `deploy/Caddyfile`（自动证书 + WS 透传），默认部署不需要

---

## 开发流程

本项目按 **Spec Kit** 的 SDD + TDD 工作流推进，规格先行：每个特性一份
`specs/NNN-<name>/`，内含 `spec.md`（WHAT/WHY + 用户故事 + FR/SC）、`plan.md`、
`research.md`（关键决策与「为什么更简单的做法不行」）、`data-model.md`、
`contracts/api.md`、`checklists/requirements.md`、`tasks.md`（实现后逐条勾选 +
实测记录）、`quickstart.md`（真实栈验收）。

| 特性 | 内容 | 状态 |
|---|---|---|
| [001-core-workflow](specs/001-core-workflow/spec.md) | 拖拽分配 + 四种编排 + ReAct 引擎 + 实时反馈 | ✅ 84/84 |
| [002-sandboxed-tools](specs/002-sandboxed-tools/spec.md) | 代码沙箱（Docker 一次性容器）+ 出网治理 + 工具目录 | ✅ 76/76 |
| [003-mcp-tool-market](specs/003-mcp-tool-market/spec.md) | 外部 MCP 工具：注册/审批/授权/调用留证 | ✅ 65/65 |
| [004-scheduled-requests](specs/004-scheduled-requests/spec.md) | 定时调度：cron 规则 → 自动建单分配 + 错过不补跑 | ✅ 65/65 |
| [005-agent-templates](specs/005-agent-templates/spec.md) | Agent 模板 + 一键克隆 + 另存为模板 + 内置模板 | ✅ 39/39 |
| [006-run-retry](specs/006-run-retry/spec.md) | 运行自动重试：瞬时失败重试 + 不重复执行 + 成本跨次累计 | ✅ 39/39 |
| [007-request-dispatch](specs/007-request-dispatch/spec.md) | 需求分派给员工 + 收件箱 + 站内通知 + 经手链 | ✅ 41/41（s8 真实栈 7/7） |
| [008-project-entity](specs/008-project-entity/spec.md) | 项目容器：需求归类 + 看板按项目筛选 + 项目 CRUD | ✅ 30/30（s9 真实栈 5/5） |
| [009-request-dependency](specs/009-request-dependency/spec.md) | 需求依赖：有向边 + 硬门禁 + 解锁通知 | ✅ 29/29（s10 真实栈 4/4） |
| [010-project-sharing](specs/010-project-sharing/spec.md) | 项目共享：成员管理 + 共享可见性 + 协作谓词 | ✅ 26/26（s11 真实栈 4/4） |
| [011-browser-walkthrough](specs/011-browser-walkthrough/spec.md) | 浏览器走查基建：s12 脚本把 008/009/010 的前端清单自动化 | ✅ 21/21（s12 终态 15/15；首轮 6 项发现已由 012/013 修完） |
| [012-error-message-passthrough](specs/012-error-message-passthrough/spec.md) | ErrorBanner 字符串直通：后端错误消息直达用户（修 011 抓出的系统性 bug） | ✅ 10/10（s12 B4 复跑转 ✅） |
| [013-s12-findings-fix](specs/013-s12-findings-fix/spec.md) | s12 挂账三项全修：viewer 项目入口/共享项目前端可见/依赖弹层刷新 | ✅ 11/11（s12 **15/15** 全绿） |
| [014-test-data-hygiene](specs/014-test-data-hygiene/spec.md) | 测试数据卫生：一键清理验收账号（FK 安全两阶段删）+ 分配目标面板重设计 | ✅ 12/12（实测 303→1 用户；s12 15/15 保持） |
| [015-ui-refresh](specs/015-ui-refresh/spec.md) | 前端全模块 UI 整改：14 个模块逐次重做 + 焦点/表单/缓存键三类基建收敛 + 三轮定点视觉迭代 | ✅ 24/24 |
| [016-error-code-unification](specs/016-error-code-unification/spec.md) | 错误码语义统一：非相关人 403 → 404（防存在性枚举），参与者缺权限仍 403 | ✅ 14/14 |
| [017-project-ownership-transfer](specs/017-project-ownership-transfer/spec.md) | 项目所有权移交：交给现有成员、`keep_as_member` 决定去留、六步校验与同名冲突回滚 | ✅ |
| [018-external-notification-channels](specs/018-external-notification-channels/spec.md) | 外部通知渠道：Webhook 通道、事件订阅、HMAC 签名、退避重试、SSRF 守卫 | ✅ |
| [019-project-member-roles](specs/019-project-member-roles/spec.md) | 项目成员角色：`editor / viewer` 两档读写与只读协作边界 | ✅ |
| [020-departments](specs/020-departments/spec.md) | 组织架构与分派范围：部门树（物化路径）+ 三档分派范围 + 人员归属 | ✅ |
| [021-dependency-graph](specs/021-dependency-graph/spec.md) | 依赖图谱：下游子图 + 拓扑序 + 关键路径 + 前置完成后自动启动 | ✅ |
| [022-invite-ops](specs/022-invite-ops/spec.md) | 邀请码运营：部门月度名额配额 + 运营统计 | ✅ |
| [023-template-sharing](specs/023-template-sharing/spec.md) | 模板团队共享 + 版本历史快照/回滚 + JSON 导入导出 | ✅ |
| [024-mcp-stdio](specs/024-mcp-stdio/spec.md) | MCP stdio 本地子进程传输 + 常驻进程池 + 命令与环境变量安全底线 | ✅ |
| [025-visual-baseline](specs/025-visual-baseline/spec.md) | 视觉回归基线：三静态页 Pillow 像素比对（2% 容差） | ✅ |
| [026-template-market](specs/026-template-market/spec.md) | 模板市场：团队模板浏览（带作者）+ 一键复制为私有副本 | ✅ |
| [027-invite-approval](specs/027-invite-approval/spec.md) | 邀请码申请与审批：成员申请 → 管理员批准即发码（继承部门配额）→ 通知 | ✅ |
| [028-deploy-smoke](specs/028-deploy-smoke/spec.md) | 本机部署 smoke（7/7）+ PITR 恢复演练（PASS） | ✅ 本机 |
| [029-request-attachment-inputs](specs/029-request-attachment-inputs/spec.md) | 需求附件直通 Agent 上下文（文本预览/多模态视觉）与沙箱只读 `/workspace/inputs/` | ✅ 10/10 |
| [030-followup-and-artifact-preview](specs/030-followup-and-artifact-preview/spec.md) | 已完成运行多轮上下文追问与受界制品页内预览 | ✅ 9/9 |
| [031-workflow-map-reduce](specs/031-workflow-map-reduce/spec.md) | `map_reduce` 并行分治 + 汇聚总结编排策略与工作流画布汇聚节点 | ✅ 9/9 |
| [032-stdio-mcp-and-upstream-chaining](specs/032-stdio-mcp-and-upstream-chaining/spec.md) | 管理端 HTTP/stdio MCP 可视化注册探测 + 上游阶段制品挂载与前置结论自动注入 | ✅ 9/9 |
| [033-project-knowledge-cards-approval](specs/033-project-knowledge-cards-approval/spec.md) | 项目共享指令与知识库自动注入 + 飞书/企微/钉钉/Slack 原生通知卡片 + 高风险工具人工审批门禁 | ✅ |
| [034-comments-providers-billing](specs/034-comments-providers-billing/spec.md) | 需求评论讨论流与 `@同事` 提及 + 多模型供应商加密管理与探针路由 + 部门/项目成本预算与多维账单报表 | ✅ 11/11 |
| [035-user-lifecycle-and-rbac](specs/035-user-lifecycle-and-rbac/spec.md) | 全局 `viewer` 只读权限对齐 + 自助改密与会话即时吊销 + 用户与个人配额管理后台 + 可配置标准 OIDC 单点登录 | ✅ 14/14 |
| [036-email-sms-notifications](specs/036-email-sms-notifications/spec.md) | 邮件（SMTP 纯文本+HTML 双格式，防邮件头注入）与短信（`webhook`/`twilio`/`aliyun`/`tencent` 多网关）外部通知通道 | ✅ 8/8 |
| [037-workflow-graph-orchestration](specs/037-workflow-graph-orchestration/spec.md) | 自研有向图工作流引擎（`graph` 策略：6 类条件分支、`join_mode=all` 并行汇聚、受界循环互评熔断）与前端可视化拓扑编辑器 | ✅ 9/9 |
| [038-sandbox-hardening-and-multipart](specs/038-sandbox-hardening-and-multipart/spec.md) | 沙箱内核级强隔离（默认 `seccomp` + 可配 `gVisor runsc` + 可选 GPU 透传 + Playwright 浏览器沙箱镜像）与 ≤200MB S3 分片断点续传及 `.docx`/`.xlsx`/`.pdf` 安全解析 | ✅ 9/9 |
| [039-org-governance-and-scheduling](specs/039-org-governance-and-scheduling/spec.md) | 部门负责人自治与跨部门派单审批/`isolated` 严格隔离 + 项目 `maintainer` 协管员与细粒度权限 + 需求工期排期甘特图/工时加权关键路径与安全批量启动 | ✅ 8/8 |
| [040-frontend-sentry-and-observability](specs/040-frontend-sentry-and-observability/spec.md) | 前端零依赖 Sentry Envelope v7 异常上报（敏感凭证脱敏/60s 指纹去重/DSN 为空零开销）+ 外部工具可观测性 Redis 跨 Worker 聚合 + Prometheus 告警低流量防抖校准 | ✅ 5/5 |
| [041-sandbox-perf-p4-p5](specs/041-sandbox-perf-p4-p5/spec.md) | 沙箱高并发性能优化：P4 `SpooledTemporaryFile(2MiB)` 流式溢盘与 `asyncio.to_thread` 非阻塞落库；P5 内存级取消看门狗（`<300ms` 单次 `SIGKILL`）与 Docker Daemon 轮询降频 | ✅ 5/5 |
| [042-staging-coldstart-and-pitr](specs/042-staging-coldstart-and-pitr/spec.md) | 隔离预发栈 `APP_ENV=production` 空库冷启动与容器内自引导验收（10/10）+ Caddy 官方语法校验 + 停服务原位换卷按中间点 `recovery_target_lsn` 精确找回误删数据的 PITR 演练 | ✅ 5/5 |
| [043-e2e-visual-and-remote-ci](specs/043-e2e-visual-and-remote-ci/spec.md) | 常驻 E2E 套件扩展至 28 例（含 7 张静态空态 + 动态业务数据页视觉回归基线）与 GitHub Actions `e2e.yml` 远端全栈实测闭环 | ✅ 5/5 |
| [044-open-ecosystem-and-triggers](specs/044-open-ecosystem-and-triggers/spec.md) | 开放生态与外部事件触发闭环：开放 API Key（作用域/独立月配额）、多模式验签入站 Webhook 触发器、飞书/Slack 双向卡片审批与 `@机器人` 回调、Agent/组发布 OpenAI 兼容 & A2A 双向协议 | ✅ 16/16 |
| [045-evals-timetravel-and-tracing](specs/045-evals-timetravel-and-tracing/spec.md) | Agent 评测（Evals）与 A/B 对比、Run 人工标注与一键沉淀、Agent Prompt 版本回滚、审批前改参（Edit-before-Approve）、Step 级时间旅行分叉重放与 OpenTelemetry GenAI 瀑布追踪 | ✅ 15/15 |
| [046-skills-persistent-sandbox-and-openapi-tools](specs/046-skills-persistent-sandbox-and-openapi-tools/spec.md) | Agent Skills（`SKILL.md`）渐进式加载、持久化 Run 级沙箱会话、一等公民 `browser_action` Playwright 工具与声明式 OpenAPI / Swagger 一键导工具 | ✅ 14/14 |
| [047-rag-knowledge-base-and-memory-governance](specs/047-rag-knowledge-base-and-memory-governance/spec.md) | PostgreSQL 持久化分块与 `pgvector` HNSW 索引、跨项目/团队级全局知识库（文件上传/切片预览/Hit Testing/Reranker/挂载）及长期记忆冲突消解、衰减治理与 Run 记忆溯源 | ✅ 10/10 |
| [048-byoa-coding-agent-and-git-pr-workflow](specs/048-byoa-coding-agent-and-git-pr-workflow/spec.md) | BYOA 外部 Coding Agent 运行时适配器（Claude Code / Codex / Gemini CLI / OpenHands / Custom CLI）、项目 Git 仓库绑定、隔离 Worktree、Code Diff 视图、QA 审查透传与一键提 PR/MR | ✅ 8/8 |
| [049-security-hardening-guardrails-dsl-and-ops](specs/049-security-hardening-guardrails-dsl-and-ops/spec.md) | `docker-socket-proxy` 提权隔离、Kata/Firecracker 白名单、运行时 LLM Guardrails（脱敏/反注入/AST 参数护栏）、工作流 YAML/JSON DSL 与单节点 Dry-Run、Kubernetes Helm Chart、AdminPage TanStack Query 迁移、i18n 与移动审批收件箱 | ✅ 9/9 |
| [050-doc-parser-i18n-e2e](specs/050-doc-parser-i18n-e2e/spec.md) | 质量闭环：企业办公文档解析增强（中文 PDF ToUnicode CMap、PPTX 幻灯片/表格/备注、加密与扫描件清晰提示）、044–049 常驻浏览器 E2E（扩展至 37 例）与视觉基线、全站壳层与核心页中/英双语一致性收口 | ✅ 15/15 |
| [051-review-diff-conflict-and-preview](specs/051-review-diff-conflict-and-preview/spec.md) | 人机验收与交付体验深化：代码 Diff 行级内联批注与一键回喂 Agent 续修、同项目活跃分支文件冲突感知与预警、HTML/SVG 零权限隔离 iframe 预览、纯离线 Mermaid 渲染、PDF 页内预览与多截图回放时间轴 | ✅ 15/15 |
| [052-workbench-mcp-im-and-kb-sync](specs/052-workbench-mcp-im-and-kb-sync/spec.md) | 工作台反向 MCP Server（`/api/v1/mcp`）、企微/钉钉双向审批与线程多轮追问、全局知识库外部 URL/Git 文档目录增量同步源 | ✅ 14/14 |
| [053-deterministic-nodes-batch-and-heartbeat](specs/053-deterministic-nodes-batch-and-heartbeat/spec.md) | 有向图确定性节点（`http` / `transform` / `approval`）、CSV/Excel 批量并发跑数与长期岗周期巡检心跳（Heartbeat） | ✅ 16/16 |
| [054-prompt-caching-guardrails-mfa-retention](specs/054-prompt-caching-guardrails-mfa-retention/spec.md) | Prompt Caching 自动注入与折扣核算、动态安全护栏策略中心、RFC 6238 TOTP 两步验证与数据保留归档清理/合规 CSV 导出 | ✅ 15/15 |
| [055-k8s-native-sandbox-and-helm-hardening](specs/055-k8s-native-sandbox-and-helm-hardening/spec.md) | Kubernetes 原生短命 Pod 沙箱执行器（零 `docker.sock` 依赖）与生产级 Helm Chart 安全加固（Migration Job / RBAC / NetworkPolicy / PDB / ServiceMonitor） | ✅ 9/9 |

分支约定：特性开发走 `feat/<name>`，每个 Phase 一次提交，完成后 fast-forward 合并回
`master` 并删除特性分支。宪法见 [.specify/memory/constitution.md](.specify/memory/constitution.md)。

---

## 已知限制

- 需求分派与外部通知（007 + 018 + 033 + 036）：站内通知是**主通道**（铃铛轮询 ≤30s 刷新未读数）；外部通知通道完整覆盖通用 Webhook、飞书/企微/钉钉/Slack 原生卡片、标准 SMTP 邮件（纯文本+HTML）与多供应商短信（`webhook`/`twilio`/`aliyun`/`tencent`），统一享受退避重试与投递审计记录。
- **错误码口径（016 起统一，不再有两套）**：
  * **非相关人**访问任何资源端点 → **404**，`message` 与「资源不存在」逐字相同。
    403/404 的差异本身就能被用来枚举他人需求/Agent/组的 id，所以归属失败必须
    和「不存在」长得一样；
  * **参与者但缺字段或动作权限** → **403**（经手人改 `project_id`、成员管理项目成员、
    admin 修改他人调度、内置模板只读）；
  * **角色不足**（viewer 调用 member/admin 端点）→ **403**，角色判定先于归属判定，
    否则 viewer 可以用状态码探测资源是否存在。
    完整矩阵与「必须保持 403」的白名单见 `specs/016-error-code-unification/contracts/api.md`。
- 账号与认证治理（035）：已支持个人自助改密（递增 `token_version` 即时吊销历史会话）、管理员后台用户管理（角色调整、停用强制下线、防自锁保护、个人月配额覆盖、重置临时密码）以及可配置的标准 OIDC 企业单点登录（PKCE `S256` + 一次性 `state`）。**不做物理删用户**（离职员工统一走停用账号保留审计与成本证据链），也**不做依赖外部 SMTP 的邮件自助找回密码**（统一走管理员重置临时密码或企业单点登录）。
- 项目容器（008 + 010 + 019）：项目**创建者即 owner**；owner 全权 + 成员按项目内角色协作（`editor` 读写、`viewer` 只读）；全局 `users.role='viewer'`（035）被加入共享项目后亦可只读浏览项目、看板需求、评论、依赖图谱与运行详情。删除项目是物理删除 + 需求归属清空
  （迁移 downgrade 同样会丢项目实体，已记入回滚面）。
- 需求依赖、排期甘特与安全批量启动（009 + 021 + 039）：门禁是**分配时的前置校验**而非需求状态（不加 blocked 态）。
  021 补齐下游链与前置完成后自动启动；039 补齐需求预计工时（`estimated_hours`）、计划开始/截止时间、项目排期甘特图视图（`GET /projects/{id}/schedule`，工时加权关键路径与拓扑推算横道）以及两步 `dry_run` 预检式安全批量启动（`POST /requests/batch-start`，自动跳过未满足前置并执行严格预算余量保护）。
- 项目共享与细粒度成员角色（010 + 019 + 039）：owner 全权 + 三档成员角色（`maintainer` 协管员、`editor` 可编辑、`viewer` 只读）及四项细粒度 `permissions` JSON 开关（管理普通成员、代为分派项目内需求、维护共享知识上下文、跨项目归类需求）；项目删除与所有权移交恒仅限 `owner`。
- **所有权移交（017）**：`POST /projects/{id}/transfer` 把项目交给现有成员，
  `keep_as_member` 决定原 owner 移交后是否保留访问（默认保留；离职场景传 `false`）。
  校验顺序固定（归属 404/403 → 自移交 409 → 目标存在 404 → 停用 400 → 只读 409 →
  非成员 409 → 同名 409），同名冲突会在事务回滚前拒绝，归属不变。
  移交给**现有成员**是刻意限制（移交是接力不是空降）；移交历史只留在审计
  （`project_transfer`），不建历史表。原 owner 自移除的 409 文案已指向此路径。
- MCP 传输（003 + 024 + 032）：HTTP 之外支持 **stdio**（本地子进程）。安全底线：不走 shell、
  命令白名单（含 `python3.13` 这类版本化解释器）、环境变量只按名透传并拦截平台核心密钥。进程生命周期是
  **常驻池 + 每进程串行锁 + 崩溃重建**（npx 冷启动数秒、MCP server 常带内存会话）。
  校验/发现/调用链与管理端注册表单均支持 `HTTP / stdio` 传输切换、零工具服务器状态展示与一键重新探测。
- 模板（005 + 023）：内置 + 私有 + **团队共享**（team 可见可用、只有所有者能改）；
  每次编辑前留快照（保留 20 个，可回滚，回滚不还原名字）；导出/导入 JSON
  （`schema_version` + 创建 schema 复校验，导入重名 409）。
  026 补了**模板市场**的实用形态：浏览团队模板（带作者）、「复制到我的」得到私有副本
  （重名自动加「（副本）」）。不做审核/评分/评论——内容平台那套对内部规模不成立。
- 邀请码运营（022）：批量发码（015 既有）+ 部门月度名额配额（`departments.invite_quota`，
  撤销不释放名额）+ 运营统计（`GET /admin/invite-codes/stats`）。
  027 补了**申请-审批流**：成员提申请（待审批上限 3 条）→ admin 批准即发码
  （走 022 的发码路径，部门配额照旧生效；配额不足时申请保持 pending）→ 结果发通知
  并可按事件订阅。不做多级审批、不与 HC/编制挂钩。
- 组织治理（020 + 034 + 039）：部门树 + 三档分派范围（全公司 / 本部门及下级 / 仅本部门）+ 部门子树月度成本预算（034）+ **部门负责人自治**（`manager_id` 可自主维护管辖子树配置与成员归属）与三档入向治理模式（`open` 默认开放协同 / `cross_approval` 跨部门派单需负责人一级审批 / `isolated` 严格部门隔离，阻止外部派单并隔离未显式通过项目共享的跨部门需求，039）。
  **默认不收紧**——`assign_scope` 默认 `all`、`isolation_mode` 默认 `open`，升级后既有行为零变化。
- `Agent.tools` 已按工具目录过滤实际注入 LLM 的工具集；未授权目录工具会返回 `denied` 结构并写入审计日志。
- `run_python` / `run_shell` 已接入 Docker 一次性容器，支持超时、取消、资源限制、输出截断与制品回收；原生 Linux 的 iptables/nftables 出网验收已在 CI 的原生 VM 上通过（`iptables-save` / `ip6tables-save` / `nft` 残留全 0，域名矩阵 18/18）。唯一例外是 `public HTTPS with DNS attribution`：它依赖宿主公网，按非门禁用例运行并在产物里留证。
- 出网规则管理、Agent 限制模式和访问查询端点已接入；TLS 解密、URL 路径/请求体级记录仍不在范围内。
- 定时调度已实现：`/schedules` 页面可建规则的周期（cron）、目标（Agent 或组）与建单模板，Celery Beat 每分钟扫描到期的规则自动建单并分配执行。错过的计划时刻**不补跑**，合并记一条 `missed` 并注明次数。周期表达式的「日期」与「星期」同时限定时按**交集**求值（`0 9 1 * 1` 只在既是 1 号又是周一那天触发），页面上已明示。beat 的资源限额按实测定（1.0 CPU / 512MB，峰值 268 MiB、无 `max` 事件、CPU 节流 12%）。
- 运行自动重试已实现（`006`）：仅对**瞬时类失败**（网关 5xx、连接失败、超时、限流）自动重试，默认「首次 + 2 次重试」共 3 次尝试，指数退避 2s→4s 带 full jitter、60s 封顶；业务类失败（配额/成本/步数/超时/取消/策略拒绝）与未知异常一律不重试。重试等待中以 `retrying` 中间态呈现，僵尸回收不会误杀它。**成本跨重试累计**（手动重试同口径）：重试花的 token 照计入配额与熔断，不再因重试重置——这让看板数字对得上真实支出，也堵住了「每次各花 490 分、上限 500 分」绕过熔断的洞。重复执行由 Redis 锁 + 状态校验双重防线拦截。
- **指标与告警（040 已校准闭环）**：`/metrics`（Prometheus 文本格式，零依赖实现）已接入，覆盖 HTTP/WS/LLM/沙箱/队列深度/成本；
  Celery 进程通过 Redis 快照合并进同一端点；`/api/v1/external-tools/observability` 已升级为基于 Redis Hash + 原子 Lua 脚本的跨 Worker 集群汇总（Redis 异常时自动平滑降级为单进程内存口径）。`deploy/observability/` 抓取配置与 8 条告警规则已补充低流量最小样本防抖门禁并通过 `promtool test rules` 正反向时序校验。
  Grafana 总览看板已就绪（`deploy/observability/grafana/`，数据源与看板全部由 provisioning
  装配，`--profile observability` 拉起即用，默认只绑 `127.0.0.1`）；管理页也有运行指标卡片。
- **备份（042 已补齐原位中间点 PITR 演练）**：两条链路并存，都成对配了演练脚本（cron 写法见该目录 README）。
  ① `backup.sh`（pg_dump + 对象目录 + manifest）+ `restore-drill.sh`：开发机实测通过；
  ② `pg_basebackup.sh`（基础备份 + **WAL 归档**）+ `pitr_restore_drill.sh` + `pitr_point_in_time_drill.sh`：**PITR 已全链路验证**，
  不仅验证了一致点恢复，还在隔离预发栈 `aw-stage` 完整实测了「基础备份 → 写入哨兵业务数据并锚定 `TARGET_LSN` → 人为 `DELETE` 误删并写入后续脏数据 → 停止应用与数据库原位重铺 `pgdata` 命名卷 → 按 `recovery_target_lsn` 精确恢复并自动 promote → 重拉全栈确认被删数据回归、后续脏写回滚」。
- **部署（042 已补齐空库冷启动与远端 SSH 双模验收）**：`deploy/deploy.sh`（迁移 → 换容器 → 健康门禁 → 失败回滚）+ `deploy/verify/s24_staging_coldstart_smoke.py`（支持本机 `-p aw-stage` 隔离预发栈 `APP_ENV=production` 空库冷启动 10/10 验收与 `--ssh user@host --base https://...` 远端主机一键验收，含官方 `caddy validate` 配置校验）。
- **异常上报（040 前后端全接入）**：后端（API + Celery，`SENTRY_DSN`）与前端（React `ErrorBoundary` + 全局 `error`/`unhandledrejection` 捕获，`FRONTEND_SENTRY_DSN` 经 `GET /api/v1/client-config` 运行时下发）均已接线；DSN 为空时零网络与运行时开销，前端内置敏感 Token/密钥脱敏、`ChunkLoadError` 过滤与 60s 同指纹限流去重，默认不送 PII。
- **压力验证**：`deploy/verify/load_test.py` 实测 100 并发 818 req/s、200 并发 0 错误，
  但 P95 在 100 并发下突破 500ms（2 vCPU 开发机），详见 `docs/load-test-2026-11-17.md`。
- 前端单测覆盖页面、store 与组件（72 文件 / 289 例）；浏览器回归另有**常驻 e2e 套件**
  （`e2e/`，pytest + Playwright，42 例：登录 / 五个主导航 / 设置二级页 / 项目新建改名 /
  成员共享可见 / 需求项目归属 / 看板 project 深链筛选 / 前置依赖阻塞与移除刷新 / 依赖图谱 / 通知通道 / 所有权移交 / 044–054 开放生态、反向 MCP、批量跑数、心跳与 TOTP MFA / 视觉回归基线）。
  跑法 `cd e2e && AW_E2E_INVITE=<码> ../backend/.venv/bin/python -m pytest -q`，
  没起栈或缺邀请码时全部 skip 而不是报红；失败自动落截图与页面文本到 `e2e/.artifacts/`。
  008/009/010 的 15 项历史清单仍由 `deploy/verify/s12_browser_walkthrough.py` 承载。
  CI 另有独立的手动 / 每周触发的 e2e job（`.github/workflows/e2e.yml`，已在 GitHub Actions 远端实测通过）。
- **视觉回归基线（025 + 043）**：覆盖 3 张隔离空态页（`/login`、纯净账号看板空态、模板中心）与 4 张含确定性业务数据的核心动态页（经典看板多优先级与前置阻塞卡片态、项目管理页、039 项目排期甘特图与关键路径弹窗、运营仪表盘总览）共 7 张 Pillow 像素基线（同平台 2% 容差 + DOM 动态时间/邮箱归一化）。
- **测试稳定性（如实记录）**：CI 现在在 **Python 3.12 与 3.15 两个版本**上跑全量测试。
  3.15 上有 2~3 个集成用例对异步时序/列表顺序敏感——单跑必过、全量偶发红，且
  每次失败的用例都不一样（三次实测分别红 6 / 3 / 2 个，互不重复）。处理方式：
  CI **只在 3.15 的 job 上**允许 `--reruns 2`，3.12 保持严格，真正的回归不会因为
  重试而漏掉。
  - **已修**：`agents` / `requests` / `groups` 列表排序缺 tie-breaker（同批创建时
    `created_at` 相同，翻页会重复或漏项）——这是**产品 bug**，不只是测试问题。
  - **根因已定位**（2026-11-20，抓到了 traceback）：`TESTING=1` 用 NullPool，
    ~2000 个用例各建各的连接；在容器内经宿主端口映射连库时偶发
    `asyncpg ... compat.timeout -> TimeoutError`——失败与用例逻辑无关，所以
    「随机、每次不同」。
  - **为什么不能靠池化解决**：试过改小连接池，一次挂了 12 个 ws 用例
    （`RuntimeError: Event loop is closed`——WS 测试跑在另一个 event loop，池里的
    连接绑在旧 loop）；池化还会把某测试的 `SET search_path` 带给后续用例
    （表现为「跑了几百个用例后突然 relation users does not exist」）。
    后者已修为 `SET LOCAL`，但结论不变：**测试隔离性优先于连接复用**，
    因此保留 NullPool + `--reruns` 兜底。CI 用 service 容器 localhost 直连，
    不经过端口转发，命中率远低于本机容器内跑测试。
- 许可证：[MIT](LICENSE)；仓库原本私有自用，开源前请复核依赖许可与部署配置中的密钥处理。

---

## 文档

| 文档 | 内容 |
|---|---|
| [docs/README.md](docs/README.md) | **文档索引**：全部文档的位置与用途 |
| [docs/architecture.md](docs/architecture.md) | 完整设计文档：领域模型、技术选型理由、执行引擎、安全设计、数据表 |
| [deploy/README.md](deploy/README.md) | 部署、生产注意、日志排查、备份与升级 |
| [docs/llm-pricing.md](docs/llm-pricing.md) | LLM 单价表口径（成本核算与熔断的基准） |
| [docs/load-test-2026-11-17.md](docs/load-test-2026-11-17.md) | 100/200 并发压测记录 |
| [docs/code-audit-2026-11-17.md](docs/code-audit-2026-11-17.md) | 2026-11-17 全量代码审查报告（含修复进度） |
| [specs/](specs/) | 001–055 五十五个特性的规格、任务清单与实测记录 |
| [.specify/memory/constitution.md](.specify/memory/constitution.md) | 项目宪法（SDD + TDD、质量门禁、安全边界） |
