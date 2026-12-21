# 任务清单：沙箱内核级强隔离扩展、浏览器/GPU 支持与大文件分片续传及文档解析（038）

**输入**: `specs/038-sandbox-hardening-and-multipart/spec.md`, `specs/038-sandbox-hardening-and-multipart/plan.md`  
**分支**: `feat/038-sandbox-hardening-and-multipart`

## Phase 1：规格、配置与沙箱镜像制品

- [X] T001 切出 `feat/038-sandbox-hardening-and-multipart` 分支并编写 `spec.md`、`plan.md`、`tasks.md`
- [ ] T002 扩展 `config.py`（`SBX_SECCOMP_MODE`、`SBX_RUNTIME`、`SBX_ALLOWED_RUNTIMES`、`SBX_GPU_ENABLED`、`SBX_GPU_DEVICES`、`MAX_MULTIPART_ATTACHMENT_SIZE_MB`、`MULTIPART_CHUNK_SIZE_MB`），新增 `deploy/sandbox/seccomp-profile.json`、`deploy/sandbox/Dockerfile.browser` 并更新 `deploy/sandbox/Dockerfile` 与 `deploy/sandbox/README.md`

## Phase 2：沙箱强隔离、S3 分片续传与安全文档解析后端实现（TDD）

- [ ] T003 [P] 编写后端单测与集成测试 `backend/tests/integration/test_038_sandbox_and_multipart.py`（覆盖 `seccomp` 默认注入、`runsc` gVisor 运行时与 GPU `DeviceRequest` 透传、非法运行时启动拦截、大文件分片 `init/resume/complete/abort` 与跨需求越权/超限清理拦截、`.docx`/`.xlsx`/`.pdf` 文本提取与 XXE/ZipBomb 防护及附件预览端点）
- [ ] T004 实现 `seccomp_profile.py`、`sandbox_client.py` 扩展、`document_parser.py`、`artifact_service.py` 分片服务与 `api/v1/requests.py` 分片/预览端点，并接入 `execute_run.py`

## Phase 3：前端分片断点续传实现与门禁验收（TDD）

- [ ] T005 [P] 编写前端单元测试 `frontend/src/components/request/__tests__/MultipartAttachmentUpload.test.ts`（覆盖 `≤20MB` 走 POST Policy、`>20MB` 自动走分片上传、`sessionStorage` 断点续传跳过已上传分片以及超 `200MB` 拦截）
- [ ] T006 实现 `frontend/src/api/requests.ts`、`attachmentUpload.ts`、`AttachmentUploader.tsx` 及 `deploy/.env.example` 配置同步，通过全套门禁并合入本地 `master`
