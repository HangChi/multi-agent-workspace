# 审计跟进记录（2026-11-20）

本文只回答一个问题：**2026-11-17 代码审查与 README「已知限制」里挂账的项，
现在各自是什么状态**。逐项可追溯到提交，未闭环的都写了原因。

上游文档：
- [code-audit-2026-11-17.md](code-audit-2026-11-17.md)（13 个编号问题）
- README「已知限制」段（长期挂账的能力缺口）

## 一、已闭环

| 原项 | 处置 | 提交 |
|---|---|---|
| 审计 #3/#4/#5/#6/#7（安全与性能） | 11-17 分支内已修，本轮复查无回归 | — |
| 审计 #10 成本按分取整 | `cost_micros` 已落地并跨重试累计 | 早前 |
| 审计 #12 运行时版本与 CI 不一致 | CI 增加 **Python 3.15 / Node 26 矩阵**，实测 3.15 全量通过 | `879c316` |
| README「错误码两套并存」 | **016 特性**：非相关人统一 404，参与者缺权限仍 403；10 份契约同步 | `de9d77c` |
| README「没有 Grafana 面板」 | 新增 Grafana 服务 + provisioning 看板（10 个 panel） | `475a392` |
| backup README「不做 PITR」 | 开 WAL 归档 + 基础备份 + **恢复演练脚本**（实测恢复 32 表 / 14 用户） | `475a392` `89bcc07` |
| README「尚未实现 Sentry」 | 可选接线：DSN 为空零开销，缺依赖只警告不阻断 | `1101966` |
| 015 T024 视觉回归基线 | 决议暂缓（理由见该 tasks.md），docs 计数修正为 23/24 | `a3b6499` |
| 版本号散落四处 | 收敛为 `app.__version__` 单一来源 + 一致性测试，升 0.2.0 | `2bf37d8` |
| 列表分页无 tie-breaker | agents/requests/groups 排序补 `id.desc()`（**真实翻页重复 bug**） | `a3b6499` |
| **远端 CI 自 11-19 持续失败** | ruff 0.17.6 规则漂移 + uv.lock 未同步，两者均已修并钉版本 | `03be9f1` |

## 二、未闭环（有明确原因）

| 项 | 状态 | 为什么现在不做 |
|---|---|---|
| 3.15 上 2~3 个集成用例偶发失败 | **根因已定位**；缓解措施保留（CI 仅 3.15 job 允许 `--reruns 2`） | 抓到 traceback：`asyncpg connect -> TimeoutError`。NullPool 下 ~2000 用例各建连接，容器内经端口映射连库时偶发超时。尝试改池化被否决——WS 测试跨 event loop（`Event loop is closed`），且 `SET search_path` 会泄漏给后续用例（已修为 `SET LOCAL`）。结论：隔离性优先，保留 NullPool + 重试 |
| 视觉回归基线（015 T024） | **已闭环（025 + 043）** | 覆盖 3 张空态页 + 4 张动态业务页（经典看板、项目管理、排期甘特弹窗、仪表盘）共 7 张 Pillow 视觉基线，且 `.github/workflows/e2e.yml` 已在远端实测通过 |
| Sentry 真实上报到项目 | **前后端均已接线（040）** | 后端 `SENTRY_DSN` + 前端 `FRONTEND_SENTRY_DSN`（运行时 `/api/v1/client-config` 下发，Envelope v7 零依赖直报、敏感脱敏、60s 指纹去重），均已通过假 transport 单测验证；填 DSN 即可投产 |
| 真机 PITR 恢复 / 生产部署 smoke | **已在隔离预发栈闭环（042）** | `s24_staging_coldstart_smoke.py --cold-start` 完成 `APP_ENV=production` 空库冷启动 10/10 验收（并支持 `--ssh` 远端主机一键验收）；`pitr_point_in_time_drill.sh` 完成停服务原位重铺 `pgdata` + 中间点 `recovery_target_lsn` 误删找回演练 |
| 告警阈值调优 | **已校准闭环（040）** | 8 条 Prometheus 告警规则补充低流量最小样本防抖阈值并通过 `promtool test rules` 正反向时序仿真测试 |
| `external-tools/observability` 的多 worker 聚合 | **已闭环（040）** | 升级为 Redis Hash + 原子 Lua 跨 Worker / 多 API 进程汇总（`source=redis_cluster`，Redis 不可达时自动降级 `process_local`） |

## 三、本轮新增的守卫（防止同类问题复发）

| 守卫 | 位置 | 防什么 |
|---|---|---|
| 版本一致性测试 | `tests/unit/test_version_consistency.py` | 改版本号漏改 pyproject / package.json |
| 响应体同构断言 | `tests/integration/test_error_code_unification.py` | 状态码改对了但 message 泄露存在性 |
| Redis 库隔离 | `tests/conftest.py` `_isolate_test_redis` | 本地开发栈与测试共用 db 0 造成的假红 |
| lint 工具钉版本 | `backend/pyproject.toml` | 补丁版本升级导致「本地绿、CI 红」 |
| 归档权限自检 | `deploy/backup/pg_basebackup.sh` | WAL 归档静默 Permission denied |

## 四、操作纪律（从本轮踩坑提炼）

1. **改 `pyproject.toml` 必须 `uv lock`**：Dockerfile 用 `--locked`，不同步会让
   镜像构建直接失败，而本地 `pip install -e .` 不会有任何提示。
2. **推送后要看 `gh run list`**：本次发现远端 CI 已红一天，本地门禁全绿掩盖了它。
3. **lint 工具用精确版本**：`>=` 让 CI 每次装最新，规则变化会随机弄红提交。
4. 排查「本地绿 CI 红」时，先比对工具版本（`ruff --version` vs CI 日志），
   再怀疑代码。
