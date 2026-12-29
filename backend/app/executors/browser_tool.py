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
_VALID_ACTIONS = frozenset(
    {"goto", "extract", "click", "fill", "screenshot", "sequence"}
)
_VALID_STEP_ACTIONS = frozenset(
    {"goto", "extract", "click", "fill", "press", "wait_for_selector", "screenshot"}
)
_MAX_BROWSER_STEPS = 20
_MAX_COOKIES = 20


def _validate_http_url(url: str) -> str:
    cleaned = url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("url 必须是合法的 http/https 地址")
    return cleaned


def _normalize_cookies(raw_cookies: Any) -> list[dict[str, Any]]:
    if raw_cookies is None:
        return []
    if not isinstance(raw_cookies, list):
        raise TypeError("cookies 必须是对象数组")
    if len(raw_cookies) > _MAX_COOKIES:
        raise ValueError(f"cookies 数量不得超过 {_MAX_COOKIES}")
    out: list[dict[str, Any]] = []
    for item in raw_cookies:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        value = str(item.get("value") or "")
        domain = str(item.get("domain") or "").strip()
        path = str(item.get("path") or "/").strip() or "/"
        if not name or not domain:
            raise ValueError("每条 cookie 必须包含非空的 name 与 domain")
        out.append(
            {
                "name": name[:200],
                "value": value[:4096],
                "domain": domain[:253],
                "path": path[:200],
            }
        )
    return out


def _normalize_steps(raw_steps: Any, *, default_wait_ms: int) -> list[dict[str, Any]]:
    if raw_steps is None:
        return []
    if not isinstance(raw_steps, list):
        raise TypeError("steps 必须是动作对象数组")
    if len(raw_steps) > _MAX_BROWSER_STEPS:
        raise ValueError(f"steps 步数不得超过 {_MAX_BROWSER_STEPS}")
    normalized: list[dict[str, Any]] = []
    for idx, step in enumerate(raw_steps, start=1):
        if not isinstance(step, dict):
            raise TypeError(f"第 {idx} 步格式必须为对象")
        act = str(step.get("action") or "").strip()
        if act not in _VALID_STEP_ACTIONS:
            raise ValueError(f"第 {idx} 步包含不支持的动作：{act!r}")
        step_url = ""
        if act == "goto":
            step_url = _validate_http_url(str(step.get("url") or ""))
        try:
            w_ms = max(0, min(int(step.get("wait_ms", default_wait_ms)), 15_000))
        except (TypeError, ValueError):
            w_ms = default_wait_ms
        normalized.append(
            {
                "action": act,
                "url": step_url,
                "selector": str(step.get("selector") or "").strip(),
                "text": str(step.get("text") or ""),
                "key": str(step.get("key") or "Enter").strip()[:40],
                "wait_ms": w_ms,
                "full_page": bool(step.get("full_page", False)),
            }
        )
    return normalized


def compile_browser_script(arguments: dict[str, Any]) -> str:
    """将结构化 `browser_action` 参数安全编译为隔离 Playwright Python 脚本。"""
    action = str(arguments.get("action") or "").strip()
    url = _validate_http_url(str(arguments.get("url") or ""))
    if action not in _VALID_ACTIONS:
        raise ValueError(f"不支持的浏览器动作：{action!r}")

    wait_ms_raw = arguments.get("wait_ms", 1000)
    try:
        wait_ms = max(0, min(int(wait_ms_raw), 15_000))
    except (TypeError, ValueError):
        wait_ms = 1000

    steps = _normalize_steps(arguments.get("steps"), default_wait_ms=wait_ms)
    if action == "sequence" and not steps:
        raise ValueError("action=sequence 时必须提供非空的 steps 动作列表")
    cookies = _normalize_cookies(arguments.get("cookies"))

    config = {
        "action": action,
        "url": url,
        "selector": str(arguments.get("selector") or "").strip(),
        "text": str(arguments.get("text") or ""),
        "wait_ms": wait_ms,
        "full_page": bool(arguments.get("full_page", False)),
        "steps": steps,
        "cookies": cookies,
    }
    encoded_cfg = json.dumps(config, ensure_ascii=False)

    return f"""import json
from pathlib import Path
from playwright.sync_api import sync_playwright

CFG = json.loads({encoded_cfg!r})

def _run_step(page, step, step_idx):
    act = step["action"]
    sel = step.get("selector") or ""
    w_ms = int(step.get("wait_ms", 0) or 0)
    out = {{"step": step_idx, "action": act}}
    if act == "goto":
        page.goto(step["url"], wait_until="domcontentloaded", timeout=30000)
        if w_ms > 0:
            page.wait_for_timeout(w_ms)
        out["url"] = page.url
        out["title"] = page.title()
        out["text"] = (page.inner_text("body") if page.locator("body").count() else "")[:4000]
    elif act == "extract":
        target = sel or "body"
        texts = page.locator(target).all_inner_texts()
        out["matches"] = [t.strip()[:2000] for t in texts[:30]]
    elif act == "click":
        if not sel:
            raise ValueError("click 动作必须提供 selector")
        page.locator(sel).first.click(timeout=10000)
        if w_ms > 0:
            page.wait_for_timeout(w_ms)
        out["url"] = page.url
        out["title"] = page.title()
        out["text"] = (page.inner_text("body") if page.locator("body").count() else "")[:3000]
    elif act == "fill":
        if not sel:
            raise ValueError("fill 动作必须提供 selector")
        page.locator(sel).first.fill(step.get("text", ""), timeout=10000)
        out["filled"] = True
    elif act == "press":
        key = step.get("key") or "Enter"
        if sel:
            page.locator(sel).first.press(key, timeout=10000)
        else:
            page.keyboard.press(key)
        if w_ms > 0:
            page.wait_for_timeout(w_ms)
        out["pressed"] = key
        out["url"] = page.url
    elif act == "wait_for_selector":
        if not sel:
            raise ValueError("wait_for_selector 动作必须提供 selector")
        page.wait_for_selector(sel, timeout=max(3000, w_ms))
        out["found"] = True
    elif act == "screenshot":
        fname = "browser_screenshot.png" if step_idx == 0 else f"browser_step_{{step_idx}}.png"
        out_path = Path("/workspace/output") / fname
        out_path.parent.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(out_path), full_page=bool(step.get("full_page", False)))
        out["artifact"] = out_path.name
        out["size_bytes"] = out_path.stat().st_size
    return out

def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={{"width": 1280, "height": 800}})
        if CFG.get("cookies"):
            context.add_cookies(CFG["cookies"])
        page = context.new_page()
        page.goto(CFG["url"], wait_until="domcontentloaded", timeout=30000)
        if CFG["wait_ms"] > 0:
            page.wait_for_timeout(CFG["wait_ms"])

        result = {{"action": CFG["action"], "url": page.url, "title": page.title()}}
        if CFG["action"] == "sequence" or CFG.get("steps"):
            step_results = []
            for idx, step in enumerate(CFG.get("steps") or [], start=1):
                step_results.append(_run_step(page, step, idx))
            result["url"] = page.url
            result["title"] = page.title()
            result["step_results"] = step_results
        else:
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
        except (TypeError, ValueError) as exc:
            return {"ok": False, "status": "invalid_input", "message": str(exc)}
        mapped_args: dict[str, Any] = {self.argument_name: script}
        if "timeout_s" in arguments:
            mapped_args["timeout_s"] = arguments["timeout_s"]
        return await super().execute(mapped_args)
