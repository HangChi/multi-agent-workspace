# 功能规格说明：前端 stdio MCP 服务器注册管理与上下游制品/前置依赖产出自动接力

**功能分支**：`feat/032-stdio-mcp-and-upstream-chaining`  
**创建日期**：2026-12-08  
**状态**：已完成  
**关联里程碑**：
- `#2` 前端补齐 `stdio` / `HTTP` MCP 工具服务器可视化注册与重新探测管理界面（收口 `024` 遗留项）
- `#6` 工作流上下游阶段制品（`pipeline` / `map_reduce`）沙箱只读挂载与提示词接力 + 前置依赖需求（`009` / `021`）结论自动注入

---

## 1. 背景与要解决的痛点

1. **痛点一：`stdio` MCP 工具注册仍停留在纯 API（`024` 前端遗留项）**
   - `024` 已在后端补齐本地子进程 `stdio` MCP 传输（命令白名单 `npx` / `uvx` / `python` / `python3` / `node` 及版本化解释器、参数数组直启禁 `shell`、环境变量仅按变量名透传并拦截平台核心密钥、常驻池单进程串行锁 + 崩溃重建）。
   - 然而管理端 `ExternalToolServers.tsx` 只能浏览并审核已发现工具版本，**既没有可视化注册 MCP 服务器的入口，也无法在首次校验未通过或尚无工具版本（`tools.length === 0`）时看到该服务器并触发重新探测**，README 亦明确记录了“前端表单的 transport 选择尚未做（只能走 API）”。

2. **痛点二：多阶段工作流与跨需求依赖“只传文字或只做门禁，文件与前置结论断链”**
   - **工作流内阶段制品断链**：`pipeline`（串行流水线）与 `map_reduce`（并行分—合汇聚）目前只把上游阶段的文本回答 `result.answer` 拼入下游提示词；一旦上游阶段在沙箱 `/workspace/output/` 生成了 CSV 数据表、JSON 中间结果、Markdown 草案或图表等 `Artifact` 文件，下游阶段沙箱中根本访问不到这些文件，也无从得知上游产出了哪些制品。
   - **跨需求依赖结论断链**：需求依赖边（`009` 门禁 + `021` 前置完成后自动启动）在 `A → B` 解锁启动 `B` 时，执行器只读取了 `B` 自身的标题和描述，完全没有将前置依赖需求 `A` 已完成的产出摘要自动带入 `B` 的上下文，导致用户仍需手工把 `A` 的结论复制粘贴进 `B`。

---

## 2. 用户故事与验收场景

### 用户故事 1 - 管理员可视化注册 `HTTP` / `stdio` MCP 服务器并触发探测（优先级：P1）

管理员在 `/settings`（外部工具审核卡片）点击「注册服务器」，可在 `Streamable HTTP` 与 `本地子进程 (stdio)` 两种传输协议间切换，完成参数录入、白名单与敏感环境变量前置校验、提交注册并对任意已注册服务器（含尚未发现工具或校验失败的服务器）一键重新触发探测。

**验收场景**：
1. **Given** 管理员打开外部工具审核面板并点击「注册服务器」，**When** 切换传输方式为 `本地子进程 (stdio)`，**Then** 界面隐藏 HTTP 端点 URL 与 HTTP 凭证表单，展示白名单命令快捷选择与输入框（`npx` / `uvx` / `python3` / `python` / `node`）、启动参数列表（实时预览 `argv` 数组，不拼 shell）及仅填变量名的 `env_keys` 输入框。
2. **Given** 管理员在 `stdio` 表单中输入非白名单命令（如 `bash`）或平台禁止透传的敏感变量名（如 `DATABASE_URL`、`JWT_SECRET`、`POSTGRES_PASSWORD`），**When** 尝试提交，**Then** 前端立即给出明确行内拦截提示且不发无效请求。
3. **Given** 管理员填写合法的 `stdio` 配置（如 `npx` + `-y @modelcontextprotocol/server-memory` + `MEMORY_FILE_PATH`）并提交，**When** `POST /api/v1/external-tool-servers` 返回 `201`，**Then** 列表刷新并展示该服务器（即便异步探测尚未产出工具版本也不会被隐藏），显示 `stdio` 标签、启动命令及验证状态，且支持点击「重新探测」调用 `POST /api/v1/external-tool-servers/{id}/validate`。

---

### 用户故事 2 - `pipeline` 与 `map_reduce` 下游阶段自动挂载上游沙箱制品并注入清单预览（优先级：P1）

当 `pipeline` 的后续阶段（`sequence > 1`）或 `map_reduce` 的汇聚节点（`sequence == 2`）启动时，Worker 自动加载上游阶段产出的全部 `Artifact` 文件，去重后以只读卷挂载到沙箱 `/workspace/upstream/`，并在提示词中注入带来源署名的制品清单与受界文本预览。

**验收场景**：
1. **Given** `pipeline` 第 1 阶段在沙箱产出了 `clean_sales.csv`（存入 MinIO `artifacts` 表），**When** 第 2 阶段启动且拥有沙箱工具（`run_python` / `run_shell`），**Then** 第 2 阶段沙箱内可通过 `/workspace/upstream/clean_sales.csv` 只读读取该文件，且提示词包含 `## 上游阶段产出制品` 清单与 CSV 受界文本预览。
2. **Given** `map_reduce` 的两个并行 Map 分支分别产出了同名文件 `report.json`，**When** 汇聚节点（`sequence == 2`）启动，**Then** 两份制品被确定性去重为 `report.json` 与 `report_2.json`，清单中分别标注各自来自哪个并行分支 Agent，且同时只读挂载至 `/workspace/upstream/`。
3. **Given** 某次普通 Run 没有任何上游阶段制品，**When** 沙箱容器启动，**Then** `SandboxRun` **不**创建多余的 `upstream` 临时卷（保持默认 2 个基础卷不变），无上游制品时零额外开销；若某个上游制品在对象存储中缺失或损坏，按单文件降级标记为“不可用”而不中断下游阶段执行。

---

### 用户故事 3 - 下游需求启动时自动注入已完成前置依赖需求的产出摘要（优先级：P1）

当某条需求配置了前置依赖需求（`RequestDependency`），在其手动分配执行或经 `021` `auto_start` 自动触发执行时，执行器自动提取全部已完成前置依赖需求的最新有效产出（兼容单 Agent、`router`、`pipeline` 末阶段、`map_reduce` 汇聚及 `fan_out` 子任务结果），按受界字数拼入 `## 前置依赖需求产出摘要`。

**验收场景**：
1. **Given** 需求 B 依赖需求 A（`A → B`），且需求 A 已执行完成并产出方案文本，**When** 需求 B 被手动或自动启动，**Then** 执行器提示词（以及 `router` 选人提示词）自动附带 `## 前置依赖需求产出摘要`，包含需求 A 的标题与受界结论内容。
2. **Given** 前置需求 A 是通过 `pipeline` 或 `fan_out` 协作组完成的（父 Run `result` 无顶层 `answer` 字段），**When** 下游需求 B 启动，**Then** 系统自动回退提取 `pipeline` 最后一阶段或 `fan_out` 各已完成子 Run 的产出文本，确保协作组前置产出不丢失。
3. **Given** 某需求未配置任何前置依赖或前置尚无文本产出，**When** 执行该需求，**Then** 提示词保持原貌，不附加空章节。

---

## 3. 边界条件与安全约束

- **`stdio` 安全红线前后端同源**：前端白名单与敏感环境变量黑名单与后端 `DEFAULT_ALLOWED_COMMANDS` / `FORBIDDEN_STDIO_ENV_KEYS` 严格对齐；`stdio` 强制 `auth_mode: 'none'`，绝不在表单采集或落库环境变量明文值。
- **沙箱只读隔离与有界内存**：`/workspace/upstream` 采用独立有界 `tmpfs` 卷，仅在存储容器侧 `rw` 注入归档、在用户脚本容器侧强制 `:ro` 只读挂载，与用户原始附件 `/workspace/inputs` 及新产出目录 `/workspace/output` 物理分离、互不污染。
- **提示词预算保护**：
  - 上游制品单文件内联文本预览上限 `6,000` 字符、总计上限 `16,000` 字符，含 NUL 字节的二进制文件跳过内联预览仅展示沙箱路径。
  - 前置依赖需求单条摘要上限 `4,000` 字符、总计上限 `12,000` 字符，超长自动截断并标注 `…（已截断）`。

---

## 4. 成功标准

- [x] **SC-001**：后端新增上下游制品挂载与前置依赖接力单元测试全部通过，既有沙箱生命周期测试（含默认双卷约束）零回归，`ruff check`、`ruff format --check`、`mypy app` 零错误。
- [x] **SC-002**：前端新增 `ExternalToolServers` 的 `stdio` / `HTTP` 注册、校验拦截、零工具服务器展示与重新探测单元测试全部通过，`eslint --max-warnings=0`、`prettier --check`、`tsc -b`、`vitest`、`vite build` 全部通过。
- [x] **SC-003**：`README.md` 中关于 `024` 前端表单 `transport` 选择的已知限制说明同步更新为已支持。
