from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

SOURCES_CONFIG_FILE = Path("sources.json")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
}


@dataclass
class SourceConfig:
    name: str
    list_url: str
    link_pattern: str = r".*"
    mode: str = "html"
    json_key: str = "urls"
    enabled: bool = True


def load_sources(config_path: Path = SOURCES_CONFIG_FILE) -> list[SourceConfig]:
    if not config_path.exists():
        return []
    raw = json.loads(config_path.read_text(encoding="utf-8"))
    items = raw.get("sources", []) if isinstance(raw, dict) else raw
    result: list[SourceConfig] = []
    for item in items or []:
        if not isinstance(item, dict) or not item.get("enabled", True):
            continue
        list_url = str(item.get("list_url") or "").strip()
        if not list_url:
            continue
        result.append(
            SourceConfig(
                name=str(item.get("name") or "custom"),
                list_url=list_url,
                link_pattern=str(item.get("link_pattern") or r".*"),
                mode=str(item.get("mode") or "html"),
                json_key=str(item.get("json_key") or "urls"),
                enabled=True,
            )
        )
    return result


def _load_json_payload(source: SourceConfig, timeout: int = 25):
    parsed = urlparse(source.list_url)
    if parsed.scheme == "file" or Path(source.list_url).exists():
        local_path = Path(parsed.path if parsed.scheme == "file" else source.list_url)
        return json.loads(local_path.read_text(encoding="utf-8"))
    resp = requests.get(source.list_url, headers=HEADERS, timeout=timeout)
    resp.raise_for_status()
    return resp.json()


def fetch_source_urls(source: SourceConfig, timeout: int = 25) -> list[str]:
    if source.mode == "json_urls":
        data = _load_json_payload(source, timeout=timeout)
        vals = data.get(source.json_key, []) if isinstance(data, dict) else data
        return [str(u).strip() for u in (vals or []) if str(u).strip()]

    resp = requests.get(source.list_url, headers=HEADERS, timeout=timeout)
    text = resp.text or ""
    print(f"[KAYNAK:{source.name}] HTTP {resp.status_code} | len={len(text)}")
    resp.raise_for_status()

    soup = BeautifulSoup(text, "html.parser")
    pattern = re.compile(source.link_pattern, re.IGNORECASE)
    found: list[str] = []
    seen: set[str] = set()

    for a in soup.find_all("a", href=True):
        full = urljoin(source.list_url, a["href"].strip()).split("#", 1)[0]
        if pattern.search(full) and full not in seen:
            seen.add(full)
            found.append(full)

    unescaped = html.unescape(text).replace("\\/", "/")
    for raw in re.findall(r"(?:https?://(?:www\.)?cimri\.com)?/brosur/[A-Za-z0-9._/?=&%-]+", unescaped):
        full = urljoin(source.list_url, raw).split("#", 1)[0]
        if pattern.search(full) and full not in seen:
            seen.add(full)
            found.append(full)
    return found


def collect_from_sources(sources: Iterable[SourceConfig]) -> list[str]:
    collected: list[str] = []
    seen: set[str] = set()
    for src in sources:
        try:
            urls = fetch_source_urls(src)
            print(f"[KAYNAK:{src.name}] {len(urls)} aday URL bulundu.")
            for u in urls:
                key = u.rstrip("/").lower()
                if key not in seen:
                    seen.add(key)
                    collected.append(u)
        except Exception as exc:
            print(f"[KAYNAK:{src.name}] Hata: {exc}")
    return collected
