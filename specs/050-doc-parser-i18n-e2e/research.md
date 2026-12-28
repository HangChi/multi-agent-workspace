# Research Notes: 050 质量闭环

## R-01: PDF 中文解析路径选择（零新增外部重型依赖 vs 第三方库）
- **Decision**: 在 `backend/app/services/document_parser.py` 中保留 `pypdf` 优先通道，同时将内置纯 Python 解析器升级为支持 **ToUnicode CMap（`beginbfchar` / `beginbfrange`）+ 加密检测（`/Encrypt`）+ 纯图片扫描件识别（`/Subtype /Image`）+ `ASCII85Decode`/`FlateDecode`**。
- **Rationale**:
  1. 仓库 `backend/uv.lock` 与 `Dockerfile` 使用 `uv sync --locked --no-dev`，且内网/离线环境可能无额外系统二进制；纯 Python 实现 ToUnicode CMap 解码无需破坏 `uv.lock` 即可准确还原标准中文/CJK 字体映射 PDF；
  2. 若部署环境已安装 `pypdf`，自动走 `pypdf.PdfReader` 获取更全面的复杂 PDF 兼容性，并对 `reader.is_encrypted` 返回明确的 `encrypted` 原因；
  3. 明确区分 `encrypted` / `image_only` / `corrupted`，彻底消除“扫描件或加密 PDF 输出乱码或泛泛报错”的痛点。
- **Alternatives considered**: 引入 `PyMuPDF`（含 C/MuPDF 原生依赖且 AGPL 许可不适合宽松 MIT 仓库）；引入宿主机 `tesseract`（增加部署体积与运维复杂度，留作后续可选扩展）。

## R-02: PPTX 解析方案
- **Decision**: 复用 `document_parser.py` 已通过安全审计的 `_open_safe_zip`（条目数 ≤ 500、解压体积 ≤ 16MB）与 `_safe_parse_xml`（阻断 XXE / Billion Laughs），纯 Python 解析 `ppt/slides/slideN.xml`（含段落、表格与嵌套组合图形）及 `ppt/notesSlides/notesSlideN.xml` 演讲者备注。
- **Rationale**: 与既有 `.docx` / `.xlsx` 保持完全一致的安全模型、零新依赖与亚秒级解析性能。

## R-03: 前端双语（i18n）收口边界
- **Decision**: 保持零外部重型依赖的轻量 `frontend/src/i18n/index.ts` + `useLocaleStore`，补齐认证壳、全局导航、设置中心、命令面板、移动审批与全部主业务页面页头/通用操作词条，并在 `SettingsPage` 明确提示适用范围。
- **Rationale**: 不引入 `i18next` 额外包体与构建风险，同时保持默认 `zh-CN` 文案完全不变，确保既有 65 份前端测试与 28 条 E2E 零回归。
