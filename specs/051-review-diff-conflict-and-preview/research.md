# Research Notes: 051 人机验收与交付体验深化

## R-01: HTML / SVG 页内预览的安全双防线
- **Decision**: 后端继续遵守 030 安全铁律（绝不以可执行 `image/svg+xml` data URI 返回，仍以纯文本源码返回）；前端对 `.html`/`.htm`/`.svg` 采用 **静态净化（剥离 `<script>`、`<iframe>`、`on*` 事件处理器与 `javascript:` URI）+ 零权限 `<iframe sandbox="" srcDoc={...}>`** 渲染，同时提供「渲染视图 / 源码」一键切换。
- **Rationale**:
  1. 既有单元测试 `test_followup_and_artifact_preview.py` 明确校验 SVG 不走可执行 data URI；
  2. `sandbox=""` 不授予 `allow-scripts` 与 `allow-same-origin`，从浏览器内核层面物理阻断脚本执行、Cookie/localStorage 访问、弹窗与顶层跳转；配合静态净化形成纵深防御。

## R-02: Mermaid 纯内网离线渲染方案
- **Decision**: 在前端 `artifactPreviewUtils.ts` 实现零依赖轻量 Mermaid SVG 布局引擎（支持 `flowchart`/`graph`、`stateDiagram`、`sequenceDiagram` 的节点、标签与箭头解析，自动拓扑分层排布生成 SVG），遇到不支持的复杂语法（如甘特图/类图特殊宏）返回 `null` 平滑回退到带说明的源码视图。
- **Rationale**: 严格满足私有化内网零外网 CDN 请求、不引入 2MB+ 重型 `mermaid` 打包体导致首屏膨胀的目标。

## R-03: 并发分支冲突检测的数据来源
- **Decision**: 直接复用 048 已落库的 `run_code_changes.files_changed_json`（每条记录保存 `path` / `status` / `additions` / `deletions`），仅扫描同 `project_id`、近 30 天、`pr_status NOT IN ('merged', 'closed')` 的活跃记录求路径交集。
- **Rationale**: 无需访问外部 Git 远程仓库、毫秒级响应（单表索引查询 `ix_run_code_changes_project`）、严格按项目隔离、零外部网络故障面。
