import asyncio
import os
import re
import subprocess
import sys
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus
from zoneinfo import ZoneInfo

import httpx
from bs4 import BeautifulSoup

from browser_engine import browser_engine
from config import TIMEZONE, WORKSPACE_DIR
from memory_db import db

TZ = ZoneInfo(TIMEZONE)

HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ar,en-US;q=0.9,en;q=0.8",
}


def _safe_workspace_path(rel_path: str) -> Path:
    p = (WORKSPACE_DIR / rel_path.lstrip("/")).resolve()
    ws = WORKSPACE_DIR.resolve()
    if ws not in p.parents and p != ws:
        raise ValueError("Path escapes workspace directory")
    return p


async def web_search(query: str, max_results: int = 6) -> dict[str, Any]:
    """Fast web search via DuckDuckGo HTML endpoint (no API key required)."""
    url = f"https://html.duckduckgo.com/html/?q={quote_plus(query)}"
    try:
        async with httpx.AsyncClient(headers=HTTP_HEADERS, timeout=15.0, follow_redirects=True) as client:
            resp = await client.get(url)
            resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "lxml")
        results = []
        for div in soup.select(".result")[: max(1, min(int(max_results), 10))]:
            a = div.select_one("a.result__a")
            snip = div.select_one(".result__snippet")
            if not a:
                continue
            results.append(
                {
                    "title": a.get_text(" ", strip=True),
                    "url": a.get("href", ""),
                    "snippet": snip.get_text(" ", strip=True) if snip else "",
                }
            )
        return {"ok": True, "query": query, "results": results}
    except Exception as exc:
        return {"ok": False, "error": f"Web search failed: {exc}"}


async def fetch_url(url: str, max_chars: int = 6000) -> dict[str, Any]:
    """Lightweight HTTP fetch & clean text extraction (great for fast price/news checks)."""
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    try:
        async with httpx.AsyncClient(headers=HTTP_HEADERS, timeout=20.0, follow_redirects=True) as client:
            resp = await client.get(url)
            resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "lxml")
        for tag in soup(["script", "style", "noscript", "svg"]):
            tag.decompose()
        title = soup.title.get_text(" ", strip=True) if soup.title else ""
        text = re.sub(r"\n{3,}", "\n\n", soup.get_text("\n", strip=True))
        return {
            "ok": True,
            "url": str(resp.url),
            "title": title,
            "text": text[:max_chars],
        }
    except Exception as exc:
        return {"ok": False, "error": f"HTTP fetch failed for {url}: {exc}"}


async def run_python(code: str, timeout_sec: int = 30) -> dict[str, Any]:
    """Execute Python code inside Enki's isolated workspace directory."""
    script_path = WORKSPACE_DIR / f"_run_{uuid.uuid4().hex[:8]}.py"
    script_path.write_text(code, encoding="utf-8")
    py_bin = sys.executable
    try:
        proc = await asyncio.create_subprocess_exec(
            py_bin,
            str(script_path),
            cwd=str(WORKSPACE_DIR),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=min(int(timeout_sec), 60))
        return {
            "ok": proc.returncode == 0,
            "returncode": proc.returncode,
            "stdout": stdout.decode("utf-8", errors="replace")[:5000],
            "stderr": stderr.decode("utf-8", errors="replace")[:3000],
        }
    except asyncio.TimeoutError:
        return {"ok": False, "error": f"Python execution timed out after {timeout_sec}s"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        try:
            script_path.unlink(missing_ok=True)
        except OSError:
            pass


async def run_shell(command: str, timeout_sec: int = 25) -> dict[str, Any]:
    """Run a shell command inside workspace/ (blocks destructive system paths)."""
    blocked = ("rm -rf /", "mkfs", ":(){", "shutdown", "reboot", ".env", "enki.db")
    low = command.lower()
    if any(b in low for b in blocked):
        return {"ok": False, "error": "Command blocked by safety policy."}
    try:
        proc = await asyncio.create_subprocess_shell(
            command,
            cwd=str(WORKSPACE_DIR),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=min(int(timeout_sec), 45))
        return {
            "ok": proc.returncode == 0,
            "returncode": proc.returncode,
            "stdout": stdout.decode("utf-8", errors="replace")[:5000],
            "stderr": stderr.decode("utf-8", errors="replace")[:3000],
        }
    except asyncio.TimeoutError:
        return {"ok": False, "error": f"Shell command timed out after {timeout_sec}s"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def write_workspace_file(filename: str, content: str) -> dict[str, Any]:
    try:
        path = _safe_workspace_path(filename)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return {"ok": True, "path": str(path.relative_to(WORKSPACE_DIR)), "bytes": len(content.encode("utf-8"))}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def read_workspace_file(filename: str) -> dict[str, Any]:
    try:
        path = _safe_workspace_path(filename)
        if not path.exists():
            return {"ok": False, "error": f"File not found: {filename}"}
        return {"ok": True, "path": filename, "content": path.read_text(encoding="utf-8", errors="replace")[:8000]}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def list_workspace_files() -> dict[str, Any]:
    files = []
    for p in sorted(WORKSPACE_DIR.rglob("*")):
        if p.is_file() and not p.name.startswith("_run_"):
            files.append({"name": str(p.relative_to(WORKSPACE_DIR)), "bytes": p.stat().st_size})
    return {"ok": True, "files": files[:60]}


def add_reminder(chat_id: int, title: str, message: str, delay_minutes: int = 0, run_at_iso: str = "") -> dict[str, Any]:
    now = datetime.now(TZ)
    if run_at_iso.strip():
        try:
            dt = datetime.fromisoformat(run_at_iso.strip())
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=TZ)
            next_run = dt.isoformat(timespec="seconds")
        except Exception as exc:
            return {"ok": False, "error": f"Invalid ISO time '{run_at_iso}': {exc}"}
    else:
        mins = max(1, int(delay_minutes or 5))
        next_run = (now + timedelta(minutes=mins)).isoformat(timespec="seconds")
    mid = db.add_monitor(
        chat_id=chat_id,
        kind="reminder",
        name=title,
        target=message,
        next_run_at=next_run,
        interval_minutes=0,
    )
    return {"ok": True, "monitor_id": mid, "next_run_at": next_run, "timezone": TIMEZONE}


def add_web_monitor(chat_id: int, name: str, url: str, condition: str, interval_minutes: int = 30) -> dict[str, Any]:
    mins = max(5, int(interval_minutes or 30))
    next_run = (datetime.now(TZ) + timedelta(minutes=1)).isoformat(timespec="seconds")
    mid = db.add_monitor(
        chat_id=chat_id,
        kind="web_watch",
        name=name,
        target=url,
        rule=condition,
        interval_minutes=mins,
        next_run_at=next_run,
    )
    return {"ok": True, "monitor_id": mid, "interval_minutes": mins, "first_check_at": next_run}


def add_recurring_task(chat_id: int, name: str, prompt: str, interval_minutes: int = 1440) -> dict[str, Any]:
    mins = max(15, int(interval_minutes or 1440))
    next_run = (datetime.now(TZ) + timedelta(minutes=mins)).isoformat(timespec="seconds")
    mid = db.add_monitor(
        chat_id=chat_id,
        kind="recurring_task",
        name=name,
        target=prompt,
        interval_minutes=mins,
        next_run_at=next_run,
    )
    return {"ok": True, "monitor_id": mid, "interval_minutes": mins, "next_run_at": next_run}
