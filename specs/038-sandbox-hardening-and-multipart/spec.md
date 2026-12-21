# 功能规格说明：沙箱内核级强隔离扩展、浏览器/GPU 支持与大文件分片续传及文档解析（038）

**特性分支**: `feat/038-sandbox-hardening-and-multipart`  
**创建日期**: 2026-12-21  
**状态**: 已确认  

## 背景与目标

系统既有沙箱（`002`）基于 Docker 命名空间、只读根文件系统、受限 `tmpfs`、无特权用户与 `iptables` 出网审计，但尚未配置细粒度系统调用过滤（`seccomp`）、内核级虚拟化运行时（gVisor `runsc`）及可选 GPU / Headless Browser 沙箱镜像；同时需求附件单次直传受限于 `20MB` 且无断点续传，对上传的 `.docx` / `.xlsx` / `.pdf` 文档缺少安全的结构化文本摘要提取。本特性一次性补齐上述安全隔离、算力/浏览器扩展与大文件文档处理能力。

---

## 用户故事与场景

### User Story 1 - 沙箱细粒度系统调用过滤与可配 gVisor / GPU / 浏览器镜像 (Priority: P1)

作为平台运维与安全负责人，我希望代码沙箱默认启用内置细粒度 `seccomp` 系统调用白名单（显式封禁 `bpf`、`ptrace`、`mount`、`kexec_load`、`unshare`、`keyctl`、`io_uring_setup` 等高危内核面），支持按配置切换 gVisor（`runsc`）内核级隔离运行时与受控 GPU 设备透传，并提供带 Headless Chromium / Playwright 与文档库预装的扩展沙箱镜像。

**独立验收**: 默认配置下每次沙箱容器启动均自动注入内置 `seccomp` JSON 策略与 `no-new-privileges`；开启 gVisor 运行时或 GPU 开关时容器参数准确携带受白名单校验的 `runtime` 与 `device_requests`，非法运行时名称在启动校验阶段即被拒绝。

**验收场景**:
1. **Given** 默认沙箱配置（`SBX_SECCOMP_MODE=builtin`），**When** Worker 创建用户代码执行容器，**Then** 容器 `security_opt` 同时包含 `no-new-privileges` 与合法的内置 `seccomp=<json>` 策略，封禁内核模块加载、挂载、调试追踪与命名空间逃逸系统调用。
2. **Given** 管理员配置 `SBX_RUNTIME=runsc`（gVisor）与 `SBX_GPU_ENABLED=true`，**When** Worker 创建执行容器，**Then** 容器参数注入 `runtime="runsc"` 及 GPU `DeviceRequest`；若配置未列入白名单的未知 `SBX_RUNTIME`，系统配置校验直接拒绝启动。
3. **Given** 仓库 `deploy/sandbox/` 目录，**When** 构建基础沙箱镜像或浏览器扩展镜像 `Dockerfile.browser`，**Then** 镜像均固定 `UID/GID 10001` 非 root 运行、无默认常驻 ENTRYPOINT，且预装文档处理依赖与（浏览器镜像）Playwright Chromium。

---

### User Story 2 - 大文件 S3 分片上传与断点续传 (Priority: P1)

作为业务需求提交人，我希望在上传超过 `20MB` 的大体积数据包、设计稿或长文档（默认最高 `200MB`）时，系统自动采用分片上传并支持网络中断后的断点续传，同时由服务端在合并完成后复核对象真实字节数以防超限滥用。

**独立验收**: 小于等于 `20MB` 的文件维持单次表单直传；大于 `20MB`（或显式调用分片接口）的文件通过 `init → 分片 PUT → complete` 完成上传，中途断开后携带原 `upload_id` 与 `key` 重新初始化即可获取已上传分片列表并仅补传剩余分片，合并后真实体积超限的对象被自动清理并拒绝。

**验收场景**:
1. **Given** 用户为需求上传一个大文件并发起分片初始化，**When** 已上传前若干分片后网络中断并携带 `upload_id` 与 `key` 重新调用初始化，**Then** 服务端返回对象存储已接收的分片号与 `ETag` 以及剩余分片的预签名上传地址，客户端无需重传已完成分片。
2. **Given** 所有分片上传完毕并调用分片合并完成接口，**When** 对象存储合并成功且实际对象体积在上限以内，**Then** 附件元数据写入需求并记录审计日志；若客户端伪造声明大小导致合并后真实体积超出上限，服务端立即删除该对象并返回 `400`。
3. **Given** 用户取消上传中的大文件分片会话，**When** 调用分片中止接口，**Then** 服务端清理对象存储中的未完成分片，防止孤儿分片占用存储空间。

---

### User Story 3 - 安全轻量文档文本解析与在线预览 (Priority: P2)

作为使用非沙箱智能体处理办公文档的用户，我希望上传 `.docx`、`.xlsx` 或 `.pdf` 附件后，系统能在严格防范压缩炸弹与 XML 外部实体注入（XXE）的前提下自动提取受界文本摘要注入智能体上下文，并支持在需求详情中在线预览附件文本摘要。

**独立验收**: 上传 `.docx`、`.xlsx`、`.pdf` 附件后，调用附件预览接口或由非沙箱 Agent 执行该需求，均能安全读取出文档正文/表格文本摘要；构造含 `<!ENTITY` 的恶意 XML 或解压体积超限的压缩包时被安全拦截而不崩溃。

**验收场景**:
1. **Given** 需求挂载了包含段落与表格的 `.docx`、多单元格 `.xlsx` 或文本型 `.pdf` 附件，**When** 执行需求或请求附件在线预览，**Then** 系统提取出清晰的正文/表格结构化文本并按字符预算安全截断。
2. **Given** 恶意构造的 `.docx`/`.xlsx` 包含 `<!DOCTYPE`/`<!ENTITY` 声明或未压缩成员总大小超过解压安全阈值，**When** 解析器读取该字节流，**Then** 解析器立即拒绝解压/解析并降级为「仅二进制挂载」提示，绝不触发内存耗尽或外部实体读取。

---

## 边界情况（Edge Cases）

- **跨需求分片越权防护**：分片 `complete`、`init`（续传模式）与 `abort` 接口必须校验 `key` 严格以 `attachments/{request_id}/` 开头，禁止借由某需求的权限操作其他需求或 `artifacts/` 前缀下的对象键。
- **macOS / 无 gVisor 开发机兼容**：`SBX_SECCOMP_MODE=builtin` 仅使用跨 Linux 内核（含 Docker Desktop Linux VM）通用的系统调用拒绝列表；`SBX_RUNTIME` 默认留空走守护进程默认运行时，仅在显式配置 `runsc` 时启用 gVisor，确保开发与生产环境平滑切换。

---

## 功能需求（Functional Requirements）

- **FR-001**: 沙箱执行器 MUST 默认向用户代码容器注入内置细粒度 `seccomp` JSON 安全策略（封禁高危内核/挂载/追踪/密钥环系统调用），并支持通过 `SBX_SECCOMP_MODE` 切换内置策略、自定义策略文件或调试模式。
- **FR-002**: 沙箱配置与执行器 MUST 支持受白名单校验的容器运行时切换（`SBX_RUNTIME`，支持 `runc` / `runsc` 等白名单值）及可选 GPU 算力设备透传（`SBX_GPU_ENABLED` / `SBX_GPU_DEVICES`）。
- **FR-003**: 仓库 MUST 提供预装文档解析库的基础沙箱构建定义、带 Headless Chromium / Playwright 的浏览器扩展沙箱构建定义（`deploy/sandbox/Dockerfile.browser`）以及落地的 `deploy/sandbox/seccomp-profile.json` 与运维文档。
- **FR-004**: 后端 MUST 提供需求附件 S3 分片上传三阶段接口（`multipart/init` 支持断点续传查询已传分片、`multipart/complete` 合并并二次核验存储层真实字节大小与键前缀、`multipart/abort` 清理未完成分片），单文件上限由 `MAX_MULTIPART_ATTACHMENT_SIZE_MB`（默认 `200MB`）独立控制，单次表单直传维持 `MAX_ATTACHMENT_SIZE_MB`（默认 `20MB`）兼容。
- **FR-005**: 前端附件上传组件 MUST 支持最高 `200MB` 附件选择：对 `≤ 20MB` 文件走既有单次 POST Policy 直传，对 `> 20MB` 文件自动走分片上传并在 `sessionStorage` 维护断点续传会话与总体进度展示。
- **FR-006**: 后端 MUST 实现防压缩炸弹与防 XXE 的安全轻量文档提取器（支持 `.docx`、`.xlsx`、`.pdf` 及纯文本/CSV/Markdown），自动接入需求执行提示词内联摘要，并提供 `GET /api/v1/requests/{request_id}/attachments/preview` 附件预览接口。
- **FR-007**: 所有新增分片完成与中止操作 MUST 遵循需求写权限校验（全局或项目 `viewer` 一律 `403`）并记录审计日志。

### 明确不含（Out of Scope）

- 不在 API/Worker 宿主进程内运行 Tesseract 等重型原生 OCR 引擎处理纯扫描图片版 PDF（扫描件 OCR 交由沙箱容器处理）。
- 不允许用户通过 API 请求参数动态指定任意 Docker `runtime` 或关闭 `seccomp`（隔离级别仅由服务端受控配置决定）。

---

## 成功标准（Success Criteria）

- **SC-001**: 沙箱容器创建参数在默认模式下 100% 携带 `no-new-privileges` 与合法的 `seccomp=<json>`；`runsc` 与 GPU 开关开启时参数准确传递，非法 `SBX_RUNTIME` 100% 启动拒绝。
- **SC-002**: 大文件分片上传、中断后携带 `upload_id` 续传跳过已传分片、跨需求键前缀越权拦截、合并后真实大小超限自动删对象拦截在集成测试中 100% 通过。
- **SC-003**: `.docx`、`.xlsx`、`.pdf` 正常文档 100% 提取出预期文本摘要，XXE 载荷与超阈值压缩包 100% 安全拦截。
- **SC-004**: 前后端新增单元/集成测试与既有 `test_attachments.py` / `test_sandbox_flow.py` 100% 通过。
