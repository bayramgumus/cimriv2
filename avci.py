from __future__ import annotations

import hashlib
import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterable
from urllib.parse import urlparse

from sources import collect_from_sources, load_sources

DEFAULT_QUEUE_PATH = Path("queue.json")
DEFAULT_SEED_PATH = Path("queue_seed.json")
DEFAULT_SEEN_PATH = Path("seen_brochures.json")
DEFAULT_HISTORY_PATH = Path("posted_history.json")
DEFAULT_JOB_PATH = Path("current_job.json")
MAX_JOB_AGE_HOURS = 12

EXCLUDE_PATH_RE = re.compile(
    r"/(?:magazalar|kategoriler|giris|kayit|favoriler|alarm|iletisim|hakkimizda|gizlilik|kullanici-sozlesmesi)(?:/|$|[?#])",
    re.IGNORECASE,
)

DATE_RE = re.compile(
    r"-(\d{1,2})-(ocak|subat|mart|nisan|mayis|haziran|temmuz|agustos|eylul|ekim|kasim|aralik)-(\d{4})(?:-|$)"
)
MONTHS = {
    "ocak": 1, "subat": 2, "mart": 3, "nisan": 4, "mayis": 5, "haziran": 6,
    "temmuz": 7, "agustos": 8, "eylul": 9, "ekim": 10, "kasim": 11, "aralik": 12,
}


def normalize_url(url: str) -> str:
    return url.strip().split("?", 1)[0].rstrip("/").lower()


def is_valid_brochure_candidate(url: str) -> bool:
    u = (url or "").strip()
    if not u or u.startswith(("javascript:", "mailto:", "tel:", "#")):
        return False
    parsed = urlparse(u)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False
    path = parsed.path.rstrip("/").lower()
    if not path or path in ("/brosur", "/brosurler"):
        return False
    if EXCLUDE_PATH_RE.search(path):
        return False
    return True


def extract_brochure_date(url: str) -> datetime | None:
    clean_url = normalize_url(url)
    date_match = DATE_RE.search(clean_url)
    if not date_match:
        return None
    try:
        return datetime(int(date_match.group(3)), MONTHS[date_match.group(2)], int(date_match.group(1)))
    except ValueError:
        return None


def filter_recent_urls(
    urls: Iterable[str],
    max_age_days: int = 21,
    allow_future_days: int = 21,
    allow_undated: bool = True,
    reference_time: datetime | None = None,
) -> tuple[list[str], dict[str, int]]:
    now = reference_time or datetime.now()
    cutoff = now - timedelta(days=max_age_days)
    upper_bound = now + timedelta(days=allow_future_days)

    dated_by_url: dict[str, tuple[str, datetime]] = {}
    undated_by_url: dict[str, str] = {}
    stats = {
        "total": 0,
        "kept_dated": 0,
        "kept_undated": 0,
        "dropped_date": 0,
        "dropped_undated": 0,
    }

    for raw_url in urls:
        url = raw_url.strip().rstrip("/")
        if not is_valid_brochure_candidate(url):
            continue
        stats["total"] += 1
        norm = normalize_url(url)
        brochure_date = extract_brochure_date(url)

        if brochure_date is None:
            if allow_undated:
                undated_by_url.setdefault(norm, url)
            else:
                stats["dropped_undated"] += 1
            continue

        if not (cutoff <= brochure_date <= upper_bound):
            stats["dropped_date"] += 1
            continue

        dated_by_url[norm] = (url, brochure_date)

    ordered_dated = [
        url for url, _ in sorted(dated_by_url.values(), key=lambda item: item[1], reverse=True)
    ]
    ordered_undated = [url for norm, url in undated_by_url.items() if norm not in dated_by_url]

    stats["kept_dated"] = len(ordered_dated)
    stats["kept_undated"] = len(ordered_undated)
    return ordered_dated + ordered_undated, stats


def load_url_list(path: Path) -> list[str]:
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    items = (
        data.get("urls", [])
        if isinstance(data, dict)
        else data
        if isinstance(data, list)
        else []
    )
    return [str(u).strip() for u in items if str(u).strip()]


def load_seen_urls(
    path: Path = DEFAULT_SEEN_PATH,
    history_path: Path = DEFAULT_HISTORY_PATH,
) -> set[str]:
    seen: set[str] = set()
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            items = (
                data.get("urls", data.get("seen", []))
                if isinstance(data, dict)
                else data
                if isinstance(data, list)
                else []
            )
            seen.update(norm for u in items if (norm := normalize_url(str(u))))
        except Exception:
            pass
    if history_path.exists():
        try:
            history_data = json.loads(history_path.read_text(encoding="utf-8"))
            if isinstance(history_data, list):
                seen.update(
                    norm
                    for item in history_data
                    if isinstance(item, dict)
                    and item.get("url")
                    and (norm := normalize_url(str(item["url"])))
                )
        except Exception:
            pass
    return seen


def should_keep_existing_job(job_path: Path, seen_urls: set[str]) -> bool:
    if not job_path.exists():
        return False
    try:
        data = json.loads(job_path.read_text(encoding="utf-8"))
    except Exception:
        return False
    if not isinstance(data, dict):
        return False

    existing_url = normalize_url(str(data.get("url") or ""))
    if not existing_url or existing_url in seen_urls:
        return False

    selected_at = data.get("selected_at")
    if selected_at:
        try:
            age = datetime.now() - datetime.fromisoformat(str(selected_at))
            if age > timedelta(hours=MAX_JOB_AGE_HOURS):
                return False
        except Exception:
            pass
    return True


def write_current_job(
    urls: list[str],
    seen_urls: set[str],
    job_path: Path = DEFAULT_JOB_PATH,
) -> None:
    if not urls:
        print("[AVCI] Kuyruk boş; current_job.json üretilmedi.")
        return
    if should_keep_existing_job(job_path, seen_urls):
        print("[AVCI] Mevcut current_job.json henüz paylaşılmamış, korundu.")
        return

    next_url = urls[0]
    norm = normalize_url(next_url)
    path_slug = urlparse(next_url).path.strip("/").split("/")[-1] or "brosur"
    brochure_id = hashlib.md5(norm.encode("utf-8")).hexdigest()[:10]
    dt = extract_brochure_date(next_url)

    job_payload = {
        "url": next_url,
        "slug": path_slug,
        "brochure_id": brochure_id,
        "date": dt.strftime("%Y-%m-%d") if dt else None,
        "selected_at": datetime.now().isoformat(timespec="seconds"),
    }
    tmp_path = job_path.with_suffix(".tmp")
    tmp_path.write_text(
        json.dumps(job_payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    tmp_path.replace(job_path)


def run(
    queue_path: Path = DEFAULT_QUEUE_PATH,
    output_path: Path = DEFAULT_QUEUE_PATH,
    max_age_days: int = 21,
    allow_future_days: int = 21,
    allow_undated: bool = True,
    seen_path: Path = DEFAULT_SEEN_PATH,
    history_path: Path = DEFAULT_HISTORY_PATH,
    job_path: Path = DEFAULT_JOB_PATH,
    seed_path: Path = DEFAULT_SEED_PATH,
) -> list[str]:
    sources = load_sources()
    live_urls = collect_from_sources(sources) if sources else []
    seed_urls = load_url_list(seed_path) if not live_urls else []
    fallback_urls = load_url_list(queue_path) if (not live_urls and not seed_urls) else []

    if live_urls:
        source_urls = live_urls
        source_label = "live"
    elif seed_urls:
        source_urls = seed_urls
        source_label = "seed_fallback"
    else:
        source_urls = fallback_urls
        source_label = "queue_fallback"

    recent_urls, date_stats = filter_recent_urls(
        source_urls,
        max_age_days=max_age_days,
        allow_future_days=allow_future_days,
        allow_undated=allow_undated,
    )
    seen_urls = load_seen_urls(seen_path, history_path=history_path)
    fresh_urls = [u for u in recent_urls if normalize_url(u) not in seen_urls]

    payload = {
        "updated_at": datetime.now().isoformat(timespec="seconds"),
        "source": source_label,
        "stats": date_stats,
        "urls": fresh_urls,
    }
    tmp_queue = output_path.with_suffix(".tmp")
    tmp_queue.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    tmp_queue.replace(output_path)

    write_current_job(fresh_urls, seen_urls=seen_urls, job_path=job_path)

    print(
        f"[AVCI] Kaynak:{source_label} | Canlı: {len(live_urls)} | Güncel: {len(recent_urls)} "
        f"(tarihli:{date_stats['kept_dated']}, tarihsiz:{date_stats['kept_undated']}, "
        f"elenen:{date_stats['dropped_date']}) | Yeni kuyruk: {len(fresh_urls)}"
    )
    for item in fresh_urls[:15]:
        print(item)
    return fresh_urls


if __name__ == "__main__":
    src = Path(sys.argv[1]) if len(sys.argv) >= 2 else DEFAULT_QUEUE_PATH
    dst = Path(sys.argv[2]) if len(sys.argv) >= 3 else src
    days = int(sys.argv[3]) if len(sys.argv) >= 4 else 21
    run(queue_path=src, output_path=dst, max_age_days=days, allow_future_days=days)
