"""一等公民浏览器交互工具（046）：`browser_action`。

在隔离 Playwright 浏览器沙箱镜像（`aw-sandbox-browser:3.12`）中执行结构化网页交互：
- `goto`：打开页面并提取标题 + 渲染后纯文本正文
- `extract`：按 CSS 选择器提取节点文本
- `click`：点击指定元素并返回变化后的页面标题与片段
- `fill`：向指定表单输入文本（可选附带提交）
- `screenshot`：将页面截图保存至 `/workspace/output/browser_screenshot.png` 自动回收为 Run 制品

全部参数通过 JSON 字面量注入脚本，零字符串拼接代码注入风险；严格继承现有 `SandboxExecutor`
的 seccomp、非 root、出网策略与超时熔断边界。
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlparse

from app.executors.catalog import to_openai_schema
from app.executors.sandbox import SandboxExecutor

BROWSER_IMAGE = "aw-sandbox-browser:3.12"
_VALID_ACTIONS = frozenset({"goto", "extract", "click", "fill", "screenshot"})


def compile_browser_script(arguments: dict[str, Any]) -> str:
    """将结构化 `browser_action` 参数安全编译为隔离 Playwright Python 脚本。"""
    action = str(arguments.get("action") or "").strip()
    url = str(arguments.get("url") or "").strip()
    if action not in _VALID_ACTIONS:
        raise ValueError(f"不支持的浏览器动作：{action!r}")
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("url 必须是合法的 http/https 地址")

    wait_ms_raw = arguments.get("wait_ms", 1000)
    try:
        wait_ms = max(0, min(int(wait_ms_raw), 15_000))
    except (TypeError, ValueError):
        wait_ms = 1000

    config = {
        "action": action,
        "url": url,
        "selector": str(arguments.get("selector") or "").strip(),
        "text": str(arguments.get("text") or ""),
        "wait_ms": wait_ms,
        "full_page": bool(arguments.get("full_page", False)),
    }
    encoded_cfg = json.dumps(config, ensure_ascii=False)

    return f"""import json
from pathlib import Path
from playwright.sync_api import sync_playwright

CFG = json.loads({encoded_cfg!r})

def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={{"width": 1280, "height": 800}})
        page = context.new_page()
        page.goto(CFG["url"], wait_until="domcontentloaded", timeout=30000)
        if CFG["wait_ms"] > 0:
            page.wait_for_timeout(CFG["wait_ms"])

        result = {{"action": CFG["action"], "url": page.url, "title": page.title()}}
        act = CFG["action"]
        sel = CFG["selector"]

        if act == "goto":
            body_text = page.inner_text("body") if page.locator("body").count() else ""
            result["text"] = body_text[:8000]
        elif act == "extract":
            target = sel or "body"
            texts = page.locator(target).all_inner_texts()
            result["matches"] = [t.strip()[:2000] for t in texts[:30]]
        elif act == "click":
            if not sel:
                raise ValueError("click 动作必须提供 selector")
            page.locator(sel).first.click(timeout=10000)
            if CFG["wait_ms"] > 0:
                page.wait_for_timeout(CFG["wait_ms"])
            result["url"] = page.url
            result["title"] = page.title()
            result["text"] = page.inner_text("body")[:4000]
        elif act == "fill":
            if not sel:
                raise ValueError("fill 动作必须提供 selector")
            page.locator(sel).first.fill(CFG["text"], timeout=10000)
            result["filled"] = True
        elif act == "screenshot":
            out_path = Path("/workspace/output/browser_screenshot.png")
            out_path.parent.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(out_path), full_page=CFG["full_page"])
            result["artifact"] = out_path.name
            result["size_bytes"] = out_path.stat().st_size

        browser.close()
        print(json.dumps(result, ensure_ascii=False))

if __name__ == "__main__":
    main()
"""


class BrowserActionExecutor(SandboxExecutor):
    """隔离 Playwright 浏览器沙箱执行器（复用 SandboxExecutor 全套隔离与出网治理）。"""

    name = "browser_action"
    language = "python"
    argument_name = "url"

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("image_override", BROWSER_IMAGE)
        # 浏览器动作固定使用专用 Playwright 镜像，不复用普通 python 持久会话
        kwargs["persistent_session"] = None
        super().__init__(**kwargs)

    def schema(self) -> dict[str, Any]:
        return to_openai_schema(self.name) or super().schema()

    async def execute(self, arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            script = compile_browser_script(arguments)
        except ValueError as exc:
            return {"ok": False, "status": "invalid_input", "message": str(exc)}
        mapped_args: dict[str, Any] = {self.argument_name: script}
        if "timeout_s" in arguments:
            mapped_args["timeout_s"] = arguments["timeout_s"]
        return await super().execute(mapped_args)
