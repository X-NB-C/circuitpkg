"""Respectful, read-only public OSHWHub discovery helper with graceful offline fallback."""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from typing import Any


@dataclass(slots=True)
class OshwhubReference:
    title: str
    url: str
    summary: str
    author: str | None = None
    views: int | None = None
    likes: int | None = None
    source: str = "oshwhub_public"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def search_oshwhub_public(keyword: str, limit: int = 5, timeout_sec: float = 6.0) -> dict[str, Any]:
    """Query public OSHWHub search results cleanly; never bypasses auth or fails hard when offline."""
    q = keyword.strip()
    if not q:
        return {"ok": False, "keyword": q, "results": [], "note": "Empty keyword"}

    search_url = f"https://oshwhub.com/search?wd={urllib.parse.quote(q)}"
    api_url = (
        "https://oshwhub.com/api/search/projects?"
        + urllib.parse.urlencode({"keyword": q, "page": 1, "pageSize": limit})
    )

    req = urllib.request.Request(
        api_url,
        headers={
            "User-Agent": "CircuitPkg/0.1 (Open-Source Hardware Reference Lookup)",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            data = json.loads(raw)
            items = _extract_items(data)
            refs = [
                OshwhubReference(
                    title=str(it.get("title") or it.get("name") or "Untitled"),
                    url=_normalize_project_url(it),
                    summary=str(it.get("description") or it.get("summary") or "")[:160],
                    author=str(it.get("author") or it.get("userName") or "") or None,
                    views=_safe_int(it.get("views") or it.get("viewCount")),
                    likes=_safe_int(it.get("likes") or it.get("likeCount")),
                ).to_dict()
                for it in items[:limit]
            ]
            return {
                "ok": True,
                "keyword": q,
                "search_page": search_url,
                "results": refs,
                "note": "Retrieved public metadata from OSHWHub." if refs else "No public JSON items returned; use search_page link or local registry.",
            }
    except Exception as exc:
        return {
            "ok": False,
            "keyword": q,
            "search_page": search_url,
            "results": [],
            "note": f"在线公开检索暂不可用（已优雅降级至本地开源模块仓）：{type(exc).__name__}",
        }


def _extract_items(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        for key in ("result", "data", "list", "items", "projects"):
            val = data.get(key)
            if isinstance(val, list):
                return [x for x in val if isinstance(x, dict)]
            if isinstance(val, dict):
                nested = _extract_items(val)
                if nested:
                    return nested
    return []


def _normalize_project_url(item: dict[str, Any]) -> str:
    url = item.get("url") or item.get("link")
    if isinstance(url, str) and url.startswith("http"):
        return url
    path = item.get("path") or item.get("slug") or item.get("uuid")
    if path:
        return f"https://oshwhub.com/{str(path).lstrip('/')}"
    return "https://oshwhub.com/"


def _safe_int(val: Any) -> int | None:
    try:
        return int(val) if val is not None else None
    except (TypeError, ValueError):
        return None
