# Implementation Plan: 041 沙箱高并发性能优化（审计 P4 & P5）

**Branch**: `feat/041-sandbox-perf-p4-p5` | **Date**: 2026-12-25 | **Spec**: [spec.md](file:///Users/songhangchi/Project/Multi-Agent%20Workspace/specs/041-sandbox-perf-p4-p5/spec.md)

## Technical Context

- **Backend**: Python 3.12+, `docker` SDK 7.x, `minio` SDK, `tempfile.SpooledTemporaryFile`, `asyncio.to_thread`
- **Target Modules**:
  - `backend/app/executors/sandbox_client.py`：`SPOOLED_ARTIFACT_MAX_MEMORY_BYTES = 2 * 1024 * 1024`、流式 `OutputFile`、`_ResourceSampler` `0.5s` 周期采样 + 首帧立即采样、指数退避 `_readiness_sleep`、幂等单次 `_kill` + 零 Docker 开销 `_CancelWatchdog`（`100ms` 内存探针，取消响应 `<300ms`）。
  - `backend/app/executors/egress_network.py`：`_start_domain_gateway` 与 `start_capture` 就绪指数退避；`NetworkCapture.assert_healthy(*, force: bool = False)` 500ms 窗口合并（`collect()` 与首次启动强制 `force=True`，异常不缓存）。
  - `backend/app/executors/sandbox.py`：`_execute_sync` 传递流式制品引用而不触发 `.data` 全量读入内存；异常路径兜底关闭流句柄。
  - `backend/app/services/artifact_service.py`：`put_bytes` 类型签名扩展支持 `BinaryIO` / `SpooledTemporaryFile` 流式分块哈希与直传。
  - `backend/app/services/sandbox_service.py` & `backend/app/orchestrator/runner.py`：`persist_sandbox_result` 使用 `await asyncio.to_thread(artifact_service.put_bytes, ...)` 非阻塞上传，并在 `finally` 中调用 `close_artifact_streams` 确保零句柄泄漏。

## Verification Plan

1. **单元测试（TDD Red -> Green）**: `backend/tests/unit/test_041_sandbox_perf_p4_p5.py` 覆盖大文件溢盘、小文件留存内存、上传异常时句柄必关、200ms 慢上传不阻塞事件循环协程、`<300ms` 取消响应延迟基线、Docker API 轮询次数压降 >75% 与 `assert_healthy(force=True)` 失败熔断。
2. **全量沙箱回归测试**: 运行全部 `backend/tests/unit/test_*sandbox*.py`、`test_*artifact*.py`、`test_*egress*.py`、`test_domain_policy.py` 与集成测试 `backend/tests/integration/test_sandbox_flow.py`。
3. **静态门禁**: `ruff check`、`ruff format --check`、`mypy app` 零告警通过。
