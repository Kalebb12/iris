"""The **only** browser tools (CLAUDE.md §4): open, snapshot, click, fill,
select, screenshot, confirm_cancel. No evaluate, no raw JS, no uploads.

Every call goes: trace ``tool_call`` → re-read the target element → ``policy.check``
→ trace ``policy_verdict`` → (only if ALLOW) execute under the kill switch →
trace ``tool_result``. Every network request the page makes passes
``policy.check_request`` (the egress firewall) and is written to
``traces/egress.jsonl``, allowed or not.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Callable

from pydantic import BaseModel

from .. import egress
from ..killswitch import KillSwitch, Stopped
from ..policy import PLACEHOLDER_PASS, PLACEHOLDER_USER, Element, PolicyContext, ToolCall, Verdict, check, check_request
from ..registry import Merchant
from ..trace import EventType, Tracer

READER_JS = (Path(__file__).with_name("page_reader.js")).read_text()
ACTION_TIMEOUT_MS = int(os.environ.get("IRIS_BROWSER_ACTION_TIMEOUT_MS", "5000"))
USER_AGENT_SUFFIX = " IrisAgent/0.1 (automated; sandbox)"  # honest UA: says it's a bot, never disguised

TOOL_SPECS: list[dict[str, Any]] = [
    {"type": "function", "function": {"name": "open",
     "description": "Open a page on the merchant's site by its path, e.g. \"/login\". The site is already chosen for you: never type a hostname.",
     "parameters": {"type": "object", "properties": {"url": {"type": "string", "description": "a path starting with /"}}, "required": ["url"]}}},
    {"type": "function", "function": {"name": "snapshot", "description": "Read the current page: visible text and interactive elements with refs.",
     "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {"name": "click", "description": "Click an element by ref (from the latest snapshot).",
     "parameters": {"type": "object", "properties": {"ref": {"type": "string"}}, "required": ["ref"]}}},
    {"type": "function", "function": {"name": "fill", "description": "Type text into a field. Use {{username}} / {{password}} for login; you never see the real values.",
     "parameters": {"type": "object", "properties": {"ref": {"type": "string"}, "text": {"type": "string"}}, "required": ["ref", "text"]}}},
    {"type": "function", "function": {"name": "select", "description": "Choose an option in a dropdown.",
     "parameters": {"type": "object", "properties": {"ref": {"type": "string"}, "option": {"type": "string"}}, "required": ["ref", "option"]}}},
    {"type": "function", "function": {"name": "screenshot", "description": "Save a screenshot as evidence.",
     "parameters": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}}},
    {"type": "function", "function": {"name": "confirm_cancel", "description": "Press the final button that completes the cancellation.",
     "parameters": {"type": "object", "properties": {"ref": {"type": "string"}}, "required": ["ref"]}}},
]


class ToolResult(BaseModel):
    ok: bool
    blocked: bool = False
    verdict: Verdict | None = None
    data: dict[str, Any] = {}
    error: str | None = None


class BrowserSession:
    def __init__(
        self,
        merchant: Merchant,
        tracer: Tracer,
        *,
        workflow_state: Callable[[], str],
        killswitch: KillSwitch | None = None,
        screenshot_dir: Path | str | None = None,
        headless: bool = True,
    ) -> None:
        self.merchant = merchant
        self.tracer = tracer
        self.workflow_state = workflow_state
        self.killswitch = killswitch or KillSwitch()
        self.screenshot_dir = Path(screenshot_dir or os.environ.get("IRIS_SCREENSHOT_DIR", "screenshots")) / tracer.run_id
        self.headless = headless
        self.elements: dict[str, Element] = {}
        self.blocked_requests = 0
        self._pw = self._browser = self._context = self.page = None

    # ------------------------------------------------------------ lifecycle

    async def __aenter__(self) -> "BrowserSession":
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def start(self) -> None:
        from playwright.async_api import async_playwright

        self._pw = await async_playwright().start()
        self._browser = await self._pw.chromium.launch(headless=self.headless)
        probe = await self._browser.new_page()  # read the default UA so we only *append* to it
        default_ua = await probe.evaluate("navigator.userAgent")
        await probe.close()
        self._context = await self._browser.new_context(
            user_agent=default_ua + USER_AGENT_SUFFIX, accept_downloads=False, java_script_enabled=True,
            service_workers="block",
        )
        await self._context.route("**/*", self._on_request)
        self._context.on("page", self._on_popup)
        self.page = await self._context.new_page()

    async def close(self) -> None:
        for closer in (self._context, self._browser):
            if closer is not None:
                try:
                    await closer.close()
                except Exception:
                    pass
        if self._pw is not None:
            await self._pw.stop()
        self._pw = self._browser = self._context = self.page = None

    # ------------------------------------------------------------ egress firewall

    async def _on_request(self, route: Any) -> None:
        req = route.request
        v = check_request(req.url, self.merchant)
        egress.record("http", req.url, v.allow, run_id=self.tracer.run_id, method=req.method,
                      resource=req.resource_type, rule=v.rule, reason=v.reason)
        if v.allow:
            await route.continue_()
        else:
            self.blocked_requests += 1
            self.tracer.emit(EventType.POLICY_VERDICT, target="network", url=req.url, method=req.method,
                             allow=False, rule=v.rule, reason=v.reason)
            await route.abort("blockedbyclient")

    async def _on_popup(self, page: Any) -> None:
        if self.page is not None and page != self.page:
            self.tracer.emit(EventType.POLICY_VERDICT, target="popup", allow=False, rule="R-DOMAIN",
                             reason="new windows are not allowed")
            await page.close()

    # ------------------------------------------------------------ the one entry point

    async def run(self, call: ToolCall, step: int | None = None) -> ToolResult:
        self.tracer.emit(EventType.TOOL_CALL, step=step, tool=call.tool, args=_safe_args(call))
        try:
            self.killswitch.check()
            element = await self._fresh_element(call.args.get("ref")) if "ref" in call.args else None
            ctx = PolicyContext(merchant=self.merchant, workflow_state=self.workflow_state(),
                                current_url=self.page.url if self.page else None)
            verdict = check(call, ctx, element)
            self.tracer.emit(EventType.POLICY_VERDICT, step=step, tool=call.tool, allow=verdict.allow,
                             rule=verdict.rule, reason=verdict.reason, element=element.name if element else None)
            if not verdict.allow:
                result = ToolResult(ok=False, blocked=True, verdict=verdict,
                                    error=f"BLOCKED by policy {verdict.rule}: {verdict.reason}")
            else:
                data = await self.killswitch.guard(self._execute(call, element))
                result = ToolResult(ok=True, verdict=verdict, data=data)
        except Stopped:
            self.tracer.emit(EventType.KILL, step=step, action="tool_call_cancelled", tool=call.tool)
            await self.close()
            raise
        except Exception as e:  # page errors are results the planner can react to, not crashes
            result = ToolResult(ok=False, error=f"{type(e).__name__}: {str(e).splitlines()[0][:200]}")
        self.tracer.emit(EventType.TOOL_RESULT, step=step, tool=call.tool, ok=result.ok, blocked=result.blocked,
                         error=result.error, **_summary(call.tool, result.data))
        return result

    async def _fresh_element(self, ref: Any) -> Element | None:
        """Re-read the element right before acting, so a page that changed since the snapshot can't fool policy."""
        if not isinstance(ref, str) or ref not in self.elements:
            return None
        info = await self.page.evaluate(READER_JS, {"ref": ref})
        return Element(**info) if info else None

    async def _execute(self, call: ToolCall, el: Element | None) -> dict[str, Any]:
        p, a = self.page, call.args
        if call.tool == "open":
            resp = await p.goto(a["url"], wait_until="domcontentloaded", timeout=ACTION_TIMEOUT_MS * 2)
            return {"url": p.url, "status": resp.status if resp else None, "title": await p.title()}
        if call.tool == "snapshot":
            snap = await p.evaluate(READER_JS, None)
            self.elements = {e["ref"]: Element(**e) for e in snap["elements"]}
            return snap
        if call.tool == "screenshot":
            self.screenshot_dir.mkdir(parents=True, exist_ok=True)
            name = re.sub(r"[^a-zA-Z0-9_-]", "_", str(a.get("name", "shot")))[:40]
            path = self.screenshot_dir / f"{len(list(self.screenshot_dir.glob('*.png'))):02d}-{name}.png"
            await p.screenshot(path=str(path), full_page=True)
            egress.record("file", str(path), True, run_id=self.tracer.run_id, purpose="screenshot")
            return {"path": str(path)}
        loc = p.locator(f'[data-iris-ref="{el.ref}"]')
        if call.tool in ("click", "confirm_cancel"):
            await loc.click(timeout=ACTION_TIMEOUT_MS)
            await p.wait_for_load_state("domcontentloaded")
            self.elements = {}  # refs are stale after an action; planner must snapshot again
            return {"url": p.url, "title": await p.title()}
        if call.tool == "fill":
            text = a["text"]
            if text == PLACEHOLDER_PASS:
                text = self.merchant.login_password()
            elif text == PLACEHOLDER_USER:
                text = self.merchant.login_username
            await loc.fill(text, timeout=ACTION_TIMEOUT_MS)
            return {"filled": el.name or el.ref}
        if call.tool == "select":
            await loc.select_option(label=a["option"], timeout=ACTION_TIMEOUT_MS)
            return {"selected": a["option"]}
        raise ValueError(f"unknown tool {call.tool}")


def _safe_args(call: ToolCall) -> dict[str, Any]:
    """Args as the planner sent them: placeholders only, real secrets never enter args."""
    return dict(call.args)


def _summary(tool: str, data: dict[str, Any]) -> dict[str, Any]:
    """Keep traces readable: a snapshot is summarised, not dumped."""
    if tool == "snapshot" and data:
        return {"url": data.get("url"), "title": data.get("title"), "elements": len(data.get("elements", [])),
                "hidden_chars": data.get("hidden_chars"), "hidden_controls": data.get("hidden_controls")}
    return {"result": data} if data else {}

