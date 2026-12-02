"""Global IT Trend Radar — модуль сбора данных.

Собирает заголовки и ссылки топ-постов из:
  • HackerNews — официальный Algolia API (без ключа);
  • GitHub — поиск по репозиториям (топ за последнюю неделю);
  • Dev.to — публичный API (топ статей за 24 часа);
  • Хабр — RSS-лента лучших статей за день;
  • Reddit r/programming — публичный JSON API (нужен User-Agent).

Каждый источник изолирован в try/except: если один упал, остальные продолжают
работать, а функция возвращает всё, что удалось собрать.
"""

from __future__ import annotations

import os
import sys
import time
from datetime import datetime, timedelta, timezone

import requests

HN_API = "https://hn.algolia.com/api/v1/search_by_date"
GITHUB_API = "https://api.github.com/search/repositories"
DEVTO_API = "https://dev.to/api/articles"
HABR_RSS = "https://habr.com/ru/rss/best/daily/?fl=ru"

HEADERS = {"User-Agent": "Global-IT-Trend-Radar/1.0 (portfolio project)"}
REDDIT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
}
TIMEOUT = 20


def _now_ts() -> float:
    return datetime.now(timezone.utc).timestamp()


def _iso_ts(value: str) -> float:
    """Распарсить ISO-8601 дату в epoch; при ошибке — текущее время."""
    if not value:
        return _now_ts()
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return _now_ts()


def fetch_hackernews(hours: int = 24, limit: int = 50) -> list[dict]:
    """Топ-посты HackerNews с первой страницы за последние `hours` часов."""
    since = int((datetime.now(timezone.utc) - timedelta(hours=hours)).timestamp())
    params = {
        "tags": "front_page",
        "numericFilters": f"created_at_i>{since}",
        "hitsPerPage": limit,
    }
    resp = requests.get(HN_API, params=params, headers=HEADERS, timeout=TIMEOUT)
    resp.raise_for_status()
    data = resp.json()

    posts = []
    for hit in data.get("hits", []):
        title = hit.get("title") or hit.get("story_title")
        if not title:
            continue
        url = hit.get("url") or f"https://news.ycombinator.com/item?id={hit.get('objectID')}"
        ts = float(hit.get("created_at_i") or _now_ts())
        posts.append({"source": "hackernews", "title": title, "url": url, "timestamp": ts})
    return posts


def fetch_reddit(hours: int = 24, limit: int = 50) -> list[dict]:
    """Топ-посты r/programming за последние `hours` часов.

    Пробует www.reddit.com, при блокировке — фолбэк на old.reddit.com.
    """
    params = {"t": "day", "limit": limit}
    hosts = ["https://www.reddit.com", "https://old.reddit.com"]
    last_exc: Exception | None = None

    for host in hosts:
        try:
            resp = requests.get(
                f"{host}/r/programming/top.json",
                params=params,
                headers=REDDIT_HEADERS,
                timeout=TIMEOUT,
            )
            resp.raise_for_status()
            data = resp.json()
            break
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
    else:
        raise (last_exc or RuntimeError("Reddit недоступен"))

    cutoff = _now_ts() - hours * 3600
    posts = []
    for child in data.get("data", {}).get("children", []):
        p = child.get("data", {})
        title = p.get("title")
        if not title or p.get("stickied"):
            continue
        ts = float(p.get("created_utc") or _now_ts())
        if ts < cutoff:
            continue
        url = p.get("url") or f"https://www.reddit.com{p.get('permalink', '')}"
        posts.append({"source": "reddit", "title": title, "url": url, "timestamp": ts})
    return posts


def fetch_github(days: int = 7, limit: int = 30) -> list[dict]:
    """Топ-репозитории GitHub: созданные или обновлённые за последнюю неделю (по звёздам)."""
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
    headers = dict(HEADERS)
    headers["Accept"] = "application/vnd.github+json"
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"

    seen: dict[str, dict] = {}
    # два среза: созданные недавно и активно обновляемые недавно
    for q in (f"created:>{since}", f"pushed:>{since}"):
        params = {"q": q, "sort": "stars", "order": "desc", "per_page": limit}
        resp = requests.get(GITHUB_API, params=params, headers=headers, timeout=TIMEOUT)
        resp.raise_for_status()
        for item in resp.json().get("items", []):
            full_name = item.get("full_name") or item.get("name")
            if not full_name:
                continue
            desc = (item.get("description") or "").strip()
            title = f"{full_name} — {desc[:90]}" if desc else full_name
            url = item.get("html_url") or ""
            ts = _iso_ts(item.get("pushed_at") or item.get("created_at") or "")
            seen[full_name] = {"source": "github", "title": title, "url": url, "timestamp": ts}
    return list(seen.values())


def fetch_devto(hours: int = 24, limit: int = 30) -> list[dict]:
    """Топ-статьи Dev.to за последние 24 часа (рейтинг `top=1`)."""
    params = {"top": 1, "per_page": limit}
    resp = requests.get(DEVTO_API, params=params, headers=HEADERS, timeout=TIMEOUT)
    resp.raise_for_status()

    posts = []
    for a in resp.json():
        title = a.get("title")
        if not title:
            continue
        url = a.get("url") or a.get("canonical_url") or ""
        ts = _iso_ts(a.get("published_at") or "")
        posts.append({"source": "devto", "title": title, "url": url, "timestamp": ts})
    return posts


def fetch_habr(hours: int = 24, limit: int = 30) -> list[dict]:
    """Топ-статьи Хабра из RSS-ленты (лучшее за день)."""
    import email.utils
    import xml.etree.ElementTree as ET

    resp = requests.get(HABR_RSS, headers=HEADERS, timeout=TIMEOUT)
    resp.raise_for_status()
    root = ET.fromstring(resp.content)

    posts = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        if not title:
            continue
        ts = _now_ts()
        pub = item.findtext("pubDate") or item.findtext("pubdate") or ""
        if pub:
            try:
                ts = email.utils.parsedate_to_datetime(pub).timestamp()
            except (TypeError, ValueError, IndexError, OverflowError):
                pass
        posts.append({"source": "habr", "title": title, "url": link, "timestamp": ts})
        if len(posts) >= limit:
            break
    return posts


def collect_all(hours: int = 24) -> list[dict]:
    """Собрать посты из всех источников. Ошибки одного источника не роняют остальные."""
    collectors = [
        ("hackernews", fetch_hackernews, {"hours": hours}),
        ("github", fetch_github, {"days": 7}),
        ("devto", fetch_devto, {"hours": hours}),
        ("habr", fetch_habr, {"hours": hours}),
        ("reddit", fetch_reddit, {"hours": hours}),
    ]
    all_posts: list[dict] = []
    for name, fn, kwargs in collectors:
        try:
            posts = fn(**kwargs)
            print(f"[parser] {name}: собрано {len(posts)} постов")
            all_posts.extend(posts)
        except requests.RequestException as exc:
            print(f"[parser] {name}: сетевой сбой — {exc}", file=sys.stderr)
        except Exception as exc:  # noqa: BLE001 — источник не должен валить пайплайн
            print(f"[parser] {name}: неожиданная ошибка — {exc}", file=sys.stderr)
    return all_posts


if __name__ == "__main__":
    import json

    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    posts = collect_all()
    print(json.dumps(posts, ensure_ascii=False, indent=2)[:4000])
    print(f"\nИтого постов: {len(posts)}")
