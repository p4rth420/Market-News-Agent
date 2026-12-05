"""Phase 1: pull headlines from RSS feeds into SQLite. No ticker filter, no scraping."""
from __future__ import annotations

import calendar
import html
import logging
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit, urlunsplit

import feedparser
import requests

from . import config
from .db import iso, utcnow

log = logging.getLogger(__name__)

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
# Auto-generated quote pages that some feeds mix in with news ("Infosys Share
# Price Highlights: Infosys Stock Price History"). They carry no news.
_TEMPLATE_RE = re.compile(r"share price highlights|stock price history|share price live updates", re.I)


def is_template_page(title: str) -> bool:
    return bool(_TEMPLATE_RE.search(title))


def clean_text(s: str | None, limit: int = 600) -> str:
    """Unescape HTML entities, drop tags, collapse whitespace."""
    if not s:
        return ""
    s = html.unescape(_TAG_RE.sub(" ", s))
    s = _WS_RE.sub(" ", s).strip()
    return s[:limit]


def normalize_url(url: str) -> str:
    """Strip query string, fragment and trailing slash so tracking variants match."""
    parts = urlsplit(url.strip())
    path = parts.path.rstrip("/")
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, "", ""))


def entry_time(entry, fallback: datetime) -> datetime:
    for key in ("published_parsed", "updated_parsed"):
        t = entry.get(key)
        if t:
            return datetime.fromtimestamp(calendar.timegm(t), tz=timezone.utc)
    return fallback


def fetch_feed(feed: config.Feed, timeout: int = 20) -> feedparser.FeedParserDict:
    resp = requests.get(feed.url, headers=config.HTTP_HEADERS, timeout=timeout)
    resp.raise_for_status()
    return feedparser.parse(resp.content)


def store_entries(conn: sqlite3.Connection, feed: config.Feed, entries, now: datetime) -> int:
    """Insert entries not already stored (by normalised URL). Returns new row count."""
    new = 0
    for e in entries:
        url = e.get("link")
        title = clean_text(e.get("title"), 300)
        if not url or not title or is_template_page(title):
            continue
        cur = conn.execute(
            """INSERT OR IGNORE INTO articles
               (url, url_norm, feed, outlet, title, summary, published_at, fetched_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                url,
                normalize_url(url),
                feed.key,
                feed.outlet,
                title,
                clean_text(e.get("summary") or e.get("description")),
                iso(entry_time(e, now)),
                iso(now),
            ),
        )
        new += cur.rowcount
    return new


def ingest(conn: sqlite3.Connection, feeds: list[config.Feed] | None = None) -> dict:
    feeds = [f for f in (feeds or config.FEEDS) if f.enabled]
    now = utcnow()
    totals = {"feeds": len(feeds), "items": 0, "new": 0, "errors": 0, "stale": 0}
    for feed in feeds:
        status, detail, n_items, n_new = "ok", None, 0, 0
        try:
            parsed = fetch_feed(feed)
            n_items = len(parsed.entries)
            n_new = store_entries(conn, feed, parsed.entries, now)
            newest = max((entry_time(e, now) for e in parsed.entries), default=None)
            if newest is None or now - newest > timedelta(days=config.STALE_FEED_DAYS):
                status = "stale"
                detail = f"newest item {newest.isoformat() if newest else 'none'}"
                totals["stale"] += 1
                log.warning("Feed %s looks stale: %s", feed.key, detail)
        except Exception as exc:  # one broken feed must not stop the run
            status, detail = "error", f"{type(exc).__name__}: {exc}"
            totals["errors"] += 1
            log.warning("Feed %s failed: %s", feed.key, detail)
        conn.execute(
            "INSERT INTO fetch_log (feed, fetched_at, status, n_items, n_new, detail) VALUES (?,?,?,?,?,?)",
            (feed.key, iso(now), status, n_items, n_new, detail),
        )
        totals["items"] += n_items
        totals["new"] += n_new
        log.info("%-15s %-6s items=%3d new=%3d", feed.key, status, n_items, n_new)
    conn.commit()
    return totals
