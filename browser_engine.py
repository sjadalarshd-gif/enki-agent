import asyncio
import time
from pathlib import Path
from typing import Any

from config import BROWSER_PROFILE_DIR, SCREENSHOTS_DIR


class CloudBrowserEngine:
    """Persistent headless Chromium browser controlled by Enki via Playwright."""

    def __init__(self) -> None:
        self._playwright = None
        self._context = None
        self._page = None
        self._lock = asyncio.Lock()
        self._elements_cache: list[dict[str, Any]] = []

    async def _ensure_started(self):
        if self._page is not None and not self._page.is_closed():
            return self._page
        from playwright.async_api import async_playwright

        if self._playwright is None:
            self._playwright = await async_playwright().start()

        if self._context is None:
            self._context = await self._playwright.chromium.launch_persistent_context(
                user_data_dir=str(BROWSER_PROFILE_DIR),
                headless=True,
                viewport={"width": 1280, "height": 800},
                locale="ar-IQ",
                user_agent=(
                    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                ),
                args=[
                    "--no-sandbox",
                    "--disable-setuid-sandbox",
                    "--disable-dev-shm-usage",
                    "--disable-blink-features=AutomationControlled",
                ],
            )
        pages = self._context.pages
        self._page = pages[0] if pages else await self._context.new_page()
        self._page.set_default_timeout(20000)
        return self._page

    async def close(self) -> None:
        async with self._lock:
            if self._context is not None:
                await self._context.close()
                self._context = None
                self._page = None
            if self._playwright is not None:
                await self._playwright.stop()
                self._playwright = None

    async def _snapshot_state(self, page, take_screenshot: bool = True) -> dict[str, Any]:
        # Extract interactive elements & readable text via JS
        js = """
        () => {
            const items = [];
            const nodes = document.querySelectorAll(
                'a, button, input, textarea, select, [role="button"], [role="link"]'
            );
            let idx = 1;
            for (const el of nodes) {
                const rect = el.getBoundingClientRect();
                const style = window.getComputedStyle(el);
                if (
                    rect.width < 4 || rect.height < 4 ||
                    style.visibility === 'hidden' || style.display === 'none' ||
                    rect.bottom < 0 || rect.top > window.innerHeight * 2.5
                ) continue;
                const tag = el.tagName.toLowerCase();
                const type = el.getAttribute('type') || '';
                const text = (
                    el.innerText || el.value || el.getAttribute('aria-label') ||
                    el.getAttribute('placeholder') || el.getAttribute('title') || ''
                ).replace(/\\s+/g, ' ').trim().slice(0, 80);
                const href = tag === 'a' ? (el.getAttribute('href') || '').slice(0, 120) : '';
                if (!text && tag !== 'input' && tag !== 'textarea') continue;
                el.setAttribute('data-enki-idx', String(idx));
                items.push({idx, tag, type, text, href});
                idx++;
                if (idx > 60) break;
            }
            const bodyText = (document.body ? document.body.innerText : '')
                .replace(/\\n{3,}/g, '\\n\\n')
                .trim()
                .slice(0, 4500);
            return {
                title: document.title || '',
                url: window.location.href,
                elements: items,
                text: bodyText,
            };
        }
        """
        data = await page.evaluate(js)
        self._elements_cache = data.get("elements", [])

        screenshot_path = ""
        if take_screenshot:
            fname = f"shot_{int(time.time() * 1000)}.png"
            out_path = SCREENSHOTS_DIR / fname
            await page.screenshot(path=str(out_path), full_page=False)
            screenshot_path = str(out_path)
            # Keep only last 15 screenshots
            shots = sorted(SCREENSHOTS_DIR.glob("shot_*.png"), key=lambda p: p.stat().st_mtime)
            for old in shots[:-15]:
                try:
                    old.unlink()
                except OSError:
                    pass

        elem_lines = []
        for el in self._elements_cache[:45]:
            desc = f"[{el['idx']}] <{el['tag']}"
            if el["type"]:
                desc += f" type={el['type']}"
            desc += f"> {el['text']}"
            if el["href"]:
                desc += f" -> {el['href']}"
            elem_lines.append(desc)

        return {
            "ok": True,
            "title": data.get("title", ""),
            "url": data.get("url", ""),
            "interactive_elements": "\n".join(elem_lines),
            "page_text": data.get("text", ""),
            "screenshot_path": screenshot_path,
        }

    async def open_url(self, url: str) -> dict[str, Any]:
        async with self._lock:
            if not url.startswith(("http://", "https://")):
                url = "https://" + url
            page = await self._ensure_started()
            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=25000)
                await asyncio.sleep(1.5)
            except Exception as exc:
                return {"ok": False, "error": f"Failed to load {url}: {exc}"}
            return await self._snapshot_state(page, take_screenshot=True)

    async def click(self, target: str) -> dict[str, Any]:
        """Click an element by its [idx] number, visible text, or CSS selector."""
        async with self._lock:
            page = await self._ensure_started()
            t = str(target).strip()
            try:
                if t.isdigit():
                    loc = page.locator(f'[data-enki-idx="{t}"]').first
                    await loc.click(timeout=10000)
                else:
                    try:
                        await page.get_by_text(t, exact=False).first.click(timeout=6000)
                    except Exception:
                        await page.locator(t).first.click(timeout=8000)
                await asyncio.sleep(1.5)
            except Exception as exc:
                return {"ok": False, "error": f"Click failed on '{target}': {exc}"}
            return await self._snapshot_state(page, take_screenshot=True)

    async def type_text(self, target: str, text: str, press_enter: bool = False) -> dict[str, Any]:
        """Fill an input element by [idx] number, placeholder/label, or CSS selector."""
        async with self._lock:
            page = await self._ensure_started()
            t = str(target).strip()
            try:
                if t.isdigit():
                    loc = page.locator(f'[data-enki-idx="{t}"]').first
                else:
                    loc = page.locator(t).first
                await loc.click(timeout=8000)
                await loc.fill(text, timeout=8000)
                if press_enter:
                    await loc.press("Enter")
                    await asyncio.sleep(2.0)
                else:
                    await asyncio.sleep(0.6)
            except Exception as exc:
                return {"ok": False, "error": f"Type failed on '{target}': {exc}"}
            return await self._snapshot_state(page, take_screenshot=True)

    async def scroll(self, direction: str = "down", pixels: int = 650) -> dict[str, Any]:
        async with self._lock:
            page = await self._ensure_started()
            delta = abs(int(pixels)) if direction.lower() != "up" else -abs(int(pixels))
            await page.mouse.wheel(0, delta)
            await asyncio.sleep(0.8)
            return await self._snapshot_state(page, take_screenshot=True)

    async def go_back(self) -> dict[str, Any]:
        async with self._lock:
            page = await self._ensure_started()
            await page.go_back(wait_until="domcontentloaded", timeout=15000)
            await asyncio.sleep(1.0)
            return await self._snapshot_state(page, take_screenshot=True)

    async def screenshot(self, full_page: bool = False) -> dict[str, Any]:
        async with self._lock:
            page = await self._ensure_started()
            fname = f"shot_{int(time.time() * 1000)}.png"
            out_path = SCREENSHOTS_DIR / fname
            await page.screenshot(path=str(out_path), full_page=full_page)
            return {
                "ok": True,
                "title": await page.title(),
                "url": page.url,
                "screenshot_path": str(out_path),
            }


browser_engine = CloudBrowserEngine()
