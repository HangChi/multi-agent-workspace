# Tasks: 041 沙箱高并发性能优化（审计 P4 & P5）

- [X] T001 编写 `specs/041-sandbox-perf-p4-p5/{spec.md,plan.md,tasks.md}` 并提交规格文档
- [X] T002 [US1][US2] 编写 TDD 单元测试 `backend/tests/unit/test_041_sandbox_perf_p4_p5.py`（覆盖 P4 溢盘/异步非阻塞落库/句柄清理 + P5 `<300ms` 取消延迟基线与 Docker 轮询次数压降）
- [X] T003 [US1] 实现 P4：`SpooledTemporaryFile(max_size=2MiB)` 流式提取、`asyncio.to_thread` 非阻塞 MinIO 上传与全路径 `close_artifact_streams` 句柄回收
- [X] T004 [US2] 实现 P5：`_CancelWatchdog` 幂等快速取消、`_ResourceSampler` 500ms 采样降频、辅助容器就绪指数退避与 `NetworkCapture.assert_healthy` 短窗口合并
- [X] T005 运行沙箱全套单测/集成测试与 `ruff` / `mypy` 门禁验证，提交并快进合并至 `master`
