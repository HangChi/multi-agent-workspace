# 实现计划：沙箱内核级强隔离扩展、浏览器/GPU 支持与大文件分片续传及文档解析（038）

**分支**: `feat/038-sandbox-hardening-and-multipart` | **规格**: `specs/038-sandbox-hardening-and-multipart/spec.md`

## 1. 架构与技术设计

### 1.1 沙箱强隔离与浏览器/GPU 扩展
- **内置 `seccomp` 策略**（`backend/app/executors/seccomp_profile.py` + `deploy/sandbox/seccomp-profile.json`）：
  - 采用 Docker OCI 标准 seccomp JSON 格式：默认放行常规用户态调用，通过高优拒绝规则（`SCMP_ACT_ERRNO`, `errnoRet: 1` EPERM）显式封禁 27 项高危内核逃逸与提权系统调用（`bpf`, `ptrace`, `process_vm_readv`, `process_vm_writev`, `kexec_load`, `kexec_file_load`, `init_module`, `finit_module`, `delete_module`, `mount`, `umount2`, `pivot_root`, `swapon`, `swapoff`, `reboot`, `unshare`, `setns`, `keyctl`, `add_key`, `request_key`, `perf_event_open`, `userfaultfd`, `io_uring_setup`, `io_uring_enter`, `io_uring_register`, `acct`, `quotactl`, `open_by_handle_at`）——之所以采用显式高危封禁集（Blacklist-on-Allow）而非极窄 Allowlist，是因为 Python 3.12 + OpenBLAS/NumPy + Chromium 在 `aarch64` 与 `x86_64` 双架构下调用号差异巨大，显式封禁全部容器逃逸/内核面可在 100% 兼容 `amd64`/`arm64`（含 macOS Docker Desktop Linux VM）的同时彻底切断已知内核提权面，与 Kubernetes `RuntimeDefault` 设计哲学一致！
- **可配置 `gVisor` 与 `GPU`（`config.py` + `sandbox_client.py`）**：
  - `SBX_SECCOMP_MODE`: `"builtin"`（默认）| `"unconfined"` | 自定义 profile 文件路径。
  - `SBX_RUNTIME`: `""`（默认守护进程运行时）| `"runc"` | `"runsc"`（gVisor）| `"sysbox-runc"`，由 `SBX_ALLOWED_RUNTIMES` 白名单在 `_guard_sandbox_config` 中启动强校验。
  - `SBX_GPU_ENABLED`: `False`（默认），`SBX_GPU_DEVICES`: `"all"` 或 `"0,1"`；启用时向容器注入 `docker.types.DeviceRequest(capabilities=[["gpu"]], count=-1 或 device_ids=[...])`。
- **浏览器与文档沙箱镜像**：
  - `deploy/sandbox/Dockerfile` 增补 `pypdf`、`python-docx`。
  - 新增 `deploy/sandbox/Dockerfile.browser`（`aw-sandbox-browser:3.12`，预装 Playwright + Chromium + 中文字体 + 非 root `10001`），更新 `deploy/sandbox/README.md`。

### 1.2 S3 分片上传与断点续传（`artifact_service.py` + `api/v1/requests.py` + `attachmentUpload.ts`）
- 配置项：`MAX_MULTIPART_ATTACHMENT_SIZE_MB=200`，`MULTIPART_CHUNK_SIZE_MB=5`（校验 `>= 5` 以满足 S3 分片最小限制）。
- 三个端点（均受 `MemberUser` 与需求写权限保护）：
  - `POST /api/v1/requests/{request_id}/attachments/multipart/init`：校验大小 `1B ~ MAX_MULTIPART_ATTACHMENT_SIZE_MB` 与 MIME 白名单；若传入已有 `upload_id` 与合法前缀 `key`（`attachments/{request_id}/...`），调用 `_list_parts` 查询已上传分片实现断点续传，否则 `_create_multipart_upload` 创建新会话；为所有未完成分片签发预签名 `PUT` URL。
  - `POST /api/v1/requests/{request_id}/attachments/multipart/complete`：校验 `key` 前缀归属本需求，调用 `_complete_multipart_upload`，随即 `stat_object` 复核合并后真实字节数（若 `<= 0` 或 `> max_multipart_bytes`，立刻 `remove_object` 并抛 `400`），写入 `request.attachments` 元数据与审计日志。
  - `POST /api/v1/requests/{request_id}/attachments/multipart/abort`：校验 `key` 前缀归属本需求，调用 `_abort_multipart_upload` 清理未完成分片。
- 前端 `attachmentUpload.ts`：
  - `MAX_ATTACHMENT_SIZE` 提升至 `200MB`，`SINGLE_UPLOAD_THRESHOLD = 20MB`。
  - `<= 20MB` 保持原 POST Policy 路径（既有单测与小文件零额外往返）；`> 20MB` 自动按 `chunk_size` 切片走 `multipart/init -> PUT parts -> multipart/complete`，通过 `sessionStorage` 记忆 `{ upload_id, key }` 实现断网重传自动续传！

### 1.3 安全轻量文档解析与预览（`app/services/document_parser.py`）
- 纯 Python 安全解析器（无外部 C 二进制崩溃风险，内置 ZIP 单文件/总解压上限 `16MB`、压缩比守卫与 XML `<!DOCTYPE`/`<!ENTITY` 拦截防 XXE）：
  - `.docx`：提取 `word/document.xml` 段落与表格行文本；
  - `.xlsx`：提取 `xl/sharedStrings.xml` 与各工作表单元格，渲染为精简表格文本；
  - `.pdf`：优先调用纯 Python `pypdf`（若环境已装）或内置 FlateDecode PDF 文本流操作符（`Tj`/`TJ`）安全提取器；
- 接入 `execute_run.py` 的 `_build_request_prompt_and_parts`，并在 `api/v1/requests.py` 新增只读端点 `GET /api/v1/requests/{request_id}/attachments/preview?key=...`。
