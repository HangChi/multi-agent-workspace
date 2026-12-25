# 可观测性（Prometheus）

## 启动

```bash
# 指标随 API 一起暴露，Prometheus / Grafana 用 profile 单独拉起
docker compose -p aw -f deploy/docker-compose.yml --profile observability up -d prometheus grafana
open http://127.0.0.1:9090            # Prometheus，只监听回环
open http://127.0.0.1:3000            # Grafana，同样只监听回环
```

Grafana 首次登录用 `.env` 里的 `GRAFANA_ADMIN_USER` / `GRAFANA_ADMIN_PASSWORD`
（默认 `admin` / `admin`，**上线前必须改**）。

抓取目标：`api:8000/metrics`（compose 网络内直连，不经 nginx —— nginx 只反代
`/api` 与 `/ws`）。想限制抓取来源就设 `METRICS_TOKEN`，并在 `prometheus.yml`
里启用 `authorization.credentials_file`。

## 暴露了什么

| 指标 | 类型 | 标签 | 用途 |
|---|---|---|---|
| `aw_http_requests_total` | counter | method / route / status | 请求量、错误率 |
| `aw_http_request_duration_seconds` | histogram | method / route | P95、慢接口定位 |
| `aw_ws_connections_active` | gauge | — | 实时连接数 |
| `aw_llm_calls_total` | counter | model / outcome | 上游失败率 |
| `aw_llm_call_duration_seconds` | histogram | model | 模型延迟 |
| `aw_llm_cost_cents_total` | counter | model | 成本（微分精度累计，渲染时是分） |
| `aw_run_terminal_total` | counter | status | 任务成败趋势 |
| `aw_sandbox_executions_total` | counter | status | 沙箱非成功速率 |
| `aw_sandbox_execution_duration_seconds` | histogram | language | 沙箱耗时 |
| `aw_celery_queue_depth` | gauge | — | 队列积压（抓取时读 broker） |

`route` 标签用的是**路由模板**（`/api/v1/runs/{run_id}`），不是真实路径：
否则每个 run_id 一条时间序列，Prometheus 会被直接撑爆。

## 告警

`alerts.yml` 里 8 条规则，阈值都对着实测基线取（见文件头注释）。每条都带
`severity` 与 `for`，可直接接 Alertmanager：

```yaml
route:
  receiver: default
  routes:
    - matchers: ['severity="critical"']
      receiver: oncall
receivers:
  - name: default
  - name: oncall
    webhook_configs:
      - url: https://your-webhook.example/alert
```

本项目刻意**不把 Alertmanager 打进 compose**：告警投递目标（webhook / 邮件 /
企业微信）属于部署环境的事，写死一个假接收端只会让人以为「告警配好了」。

## 契约门禁

`deploy/verify/test_alert_rules.py` 会比对「告警表达式里引用的指标」与
「`app/core/metrics.py` 实际注册的指标」。这条门禁的意义在于：
**告警里写错指标名，Prometheus 不报错，规则只是永远不触发** —— 看起来配了告警，
出事时一条都不响。`promtool check rules` 只校验语法，查不出这类问题。

另外它还强制：每条规则必须有 `severity`、`for`、`summary`；每个暴露的指标要么
出现在某条规则里，要么在 `intentionally_unwatched` 里显式登记。

## 规则行为测试（promtool）

契约测试只看「指标名对不对」，看不出「阈值写反、`for` 写成 0、分母写错」——
这些规则语法合法、指标名也对，只是永远不响或一有流量就响。

`alerts_test.yml` 用构造的时间序列验证每条规则的**触发行为**，两类断言都有：
该触发时必须触发，不该触发时必须沉默。

```bash
docker run --rm --entrypoint promtool \
  -v "$PWD/deploy/observability:/cfg:ro" -w /cfg \
  prom/prometheus:v3.14.0 test rules alerts_test.yml
# SUCCESS
```

CI 的 image 作业会跑这一步（runner 自带 docker，不需要额外的 Prometheus 服务）。

> ⚠️ promtool 要求 `exp_annotations` 与告警文案**逐字一致**，包括 `{{ $value }}`
> 渲染后的值。改措辞或改输入序列时必须同步期望值——这不是多余负担：
> 告警文案是值班时唯一的信息来源，改它本来就该有人看一眼。

## Grafana 面板

`grafana/` 下是完整的 provisioning，容器起来就是可用状态（不需要手工点选数据源、
不需要导入 JSON）：

```
grafana/
  provisioning/datasources/prometheus.yml   # 数据源，uid 固定为 aw-prometheus
  provisioning/dashboards/dashboards.yml    # 看板加载规则
  dashboards/aw-overview.json               # 总览看板（10 个 panel）
```

**`allowUiUpdates=false` 是刻意的**：看板是仓库里的代码，界面上改了会在下次重启
被覆盖。要改面板请改 JSON 并提交——「告警/看板口径是什么时候、被谁改的」才是
需要留痕的东西。

总览看板覆盖：请求速率（按状态码）、5xx 比例（带 2% / 5% 阈值着色）、P95 延迟、
LLM 成本（元/小时，按模型）、LLM 调用速率（按 outcome）、Run 终态速率、
沙箱执行、Celery 队列积压、活跃 WS 连接、Prometheus 抓取状态。

> 改数据源 uid 时**必须同步改** `aw-overview.json` 里的 `datasource.uid`，
> 否则看板打开后每个 panel 都是「Datasource not found」。

## 管理页里的运行期计数器

除了 Prometheus，`/settings/admin` 页有一块「外部 MCP 运行指标」，读的是
`GET /external-tools/observability`。它和 Prometheus 的关系要分清：

| | Prometheus | 管理页计数器 |
|---|---|---|
| 口径 | 全局聚合（多 worker 合并） | **跨 Worker + 多 API 进程 Redis 全局聚合**（`ext_obs:*`，Redis 不可达时自动回退至进程本地） |
| 保留 | 15 天（TSDB） | 滚动 7 天 TTL（告警窗口默认最近 60 分钟） |
| 用途 | 趋势、告警 | 现场排障：全集群外部 MCP 最近遇到了哪些认证/策略/漂移异常 |

`external_observability` 的告警阈值（auth_error ≥5、policy_denied ≥10 等）
现已通过 Redis Hash 原子 `HINCRBY` 与单调时间戳跨所有 Celery Worker 和 API 进程全局合并（040），不再出现「Worker 侧调用报错但 API 管理页计数恒为 0」的盲区。

## 阈值实测校准（040 已闭环）

- 已结合压测基线（100 并发 818 req/s、空载 P95 3.3~12.2ms、压测峰值 51ms）与 002/003 沙箱并发实测完成 8 条规则校准，并为三类比例型告警补齐**闲时最小流量防抖门限**：
  - `AwApiHighErrorRate`：`5xx > 5%` 且总速率 `>= 0.05 req/s`（5 分钟至少约 15 次请求），消除半夜单次探测失败导致 100% 假告警；
  - `AwRunFailureRate`：`失败+超时 > 30%` 且终态速率 `>= 0.005/s`（15 分钟至少约 5 个终态 Run）；
  - `AwLlmErrorRate`：`错误+超时 > 20%` 且调用速率 `>= 0.01/s`（10 分钟至少约 6 次调用）。
- 全部规则均同时通过 `deploy/verify/test_alert_rules.py` 指标契约门禁与 `promtool test rules alerts_test.yml` 正反向时间序列行为测试。
