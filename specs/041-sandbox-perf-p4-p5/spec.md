# Feature Specification: 沙箱高并发性能优化（审计 P4 流式溢盘异步落库 & P5 轮询降频与低延迟取消）

**Feature Branch**: `feat/041-sandbox-perf-p4-p5`  
**Created**: 2026-12-25  
**Status**: Implemented  
**Source**: `docs/code-audit-2026-11-21.md`（P4 & P5 挂账项收口）

## 背景与目标

针对 2026-11-21 全量代码审计中挂账的两项沙箱高并发性能隐患进行收口：

1. **P4 — 沙箱制品全量驻留内存与事件循环内同步上传 MinIO**：
   - 现状：`SandboxRun.iter_output_files` 使用 `handle.read()` 将 `/workspace/output` 下每个文件一次性读入 `bytes`（单次上限 50MB × 4 并发 = 最高 200MB 瞬时常驻内存），随后 `sandbox_service.persist_sandbox_result` 在 asyncio 事件循环协程中同步调用 `artifact_service.put_bytes` 直传 MinIO，网络抖动期间会阻塞 `cancellation_probe` 与同进程其他并发协程。
   - 目标：使用 `SpooledTemporaryFile(max_size=2 MiB)` 流式接收 tar 归档产物（≤2 MiB 小文件驻留内存零磁盘开销，>2 MiB 大文件自动溢盘不占 Worker RAM），保持 `OutputFile.data` 按需读取向后兼容；在 `persist_sandbox_result` 中通过 `asyncio.to_thread` 将 MinIO 上传卸载至线程池，并在所有正常/异常退出路径强制关闭临时文件句柄。

2. **P5 — Docker Daemon 高频轮询压降与取消响应延迟基线**：
   - 现状：`_ResourceSampler` 每 `100ms` 调一次 `container.stats(one_shot=True)`（60 秒 600 次），存储与网络辅助容器启动就绪采用 `20ms` 固定忙轮询（`logs()` / `reload()`），域策略 `assert_healthy()` 在毫秒级连续调用中重复触发 `reload() + exec_run()`，而主等待循环 `container.wait(timeout=1.0)` 导致运行中取消的最坏响应延迟高达 `1000ms`。
   - 目标：
     - 引入零 Docker 开销的内存级取消看门狗（`100ms` 检查 `abort_check`，命中即幂等发送单次 `SIGKILL` 唤醒阻塞 `wait`），将运行中取消响应延迟压降至 **<300ms**（实测目标 ≤150ms），同时保持常规运行 `wait` 轮询周期为 `1.0s` 不额外增加 Daemon 请求；
     - `_ResourceSampler` 保留启动首帧立即采样（确保短耗时脚本不丢资源峰值），将周期采样间隔放宽至 `500ms`（60 秒 `stats` 调用减少 80%）；
     - `_start_storage`、`_start_domain_gateway`、`start_capture` 启动就绪探测改为有界指数退避（`20ms -> 40ms -> 80ms -> 160ms` 封顶）；
     - `NetworkCapture.assert_healthy` 增加 `500ms` 短窗口幂等合并（严格小于 `800ms` 心跳阈值与 `1s` 内核 nft 租约，且 `collect()` 终态审计与首次就绪强制 `force=True` 实时核验，失败绝不缓存）。

## User Stories & Acceptance Criteria

### User Story 1 - 大体积沙箱制品流式溢盘与非阻塞上传 (Priority: P1)

当多并发沙箱脚本产出超过 2 MiB 的数据文件（如 CSV/模型权重/压缩包）或对象存储出现网络延迟时，Worker 内存占用受界且 asyncio 事件循环保持毫秒级响应。

**Acceptance Scenarios**:
1. **Given** 沙箱脚本在 `/workspace/output` 生成 3 MiB 文件与 1 KiB 小文件，**When** `iter_output_files()` 流式提取，**Then** 3 MiB 文件自动溢盘至 `SpooledTemporaryFile`（`_rolled == True`），1 KiB 小文件保留在内存缓冲（`_rolled == False`），两者内容与服务端计算的 `sha256` 完整一致。
2. **Given** MinIO `put_object` 耗时 200ms，**When** `persist_sandbox_result` 上传多个沙箱制品同时并发运行 20ms 心跳协程（模拟 `cancellation_probe`），**Then** 心跳协程在上传期间持续调度无饥饿（最大调度间隔 <100ms），且无论上传成功或抛错，所有 `SpooledTemporaryFile` 句柄均在 `finally` 中关闭。

---

### User Story 2 - 低延迟取消响应与 Docker Daemon 轮询压降 (Priority: P1)

当用户在沙箱长耗时执行中途点击取消，或 4 槽位满载运行 60 秒脚本时，取消操作在 300ms 内完成 `SIGKILL` 回收，且 Docker Daemon API 调用量显著下降。

**Acceptance Scenarios**:
1. **Given** 沙箱容器正在阻塞执行（`wait(timeout=1.0)`），**When** `abort_check` 在启动 80ms 后翻转为 `True`，**Then** 取消看门狗立即触发单次 `SIGKILL` 唤醒等待循环，`execute()` 在 `abort_check` 翻转后 `<300ms` 内返回 `cancelled=True`，且 `container.kill` 仅发送一次 `SIGKILL`。
2. **Given** 沙箱运行及辅助容器慢启动场景，**When** 统计 `_ResourceSampler`、就绪探测与 `assert_healthy` 的 Docker SDK 调用次数，**Then** 相比原 `100ms stats + 20ms 固定轮询 + 无合并健康检查` 基线，Docker API 轮询调用次数下降 >75%，且短脚本首帧资源采样、出网辅助容器异常秒级熔断（fail-closed）与终态审计完整性保持 100% 不退化。
