# Tasks: 029-request-attachment-inputs

- [x] **T001** 编写后端红灯单测（文件名净化与去重、对象存储读取与缺失降级、沙箱只读输入卷生命周期、文本内联预览与多模态回退）
- [x] **T002** 编写前端红灯单测（新建需求表单选附件随单上传、运行详情页输入附件展示与下载）
- [x] **T003** 实现 `artifact_service` 附件名净化去重、受界对象读取与异步加载封装
- [x] **T004** 实现 `sandbox_client` / `sandbox` / `catalog` 的 `/workspace/inputs` 只读输入卷挂载与清理
- [x] **T005** 实现 `execute_run` / `runner` / `llm` 提示词清单、受界文本预览注入及多模态图片自动降级重试
- [x] **T006** 实现前端通用上传函数抽离、`RequestForm` + `BoardPage` 建单随传附件及 `RunDetailPage` 输入附件条
- [x] **T007** 全量运行 `ruff`、`mypy`、`eslint`、`prettier`、`tsc`、`vitest`、`vite build` 门禁并回勾验收记录
