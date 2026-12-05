"""SQLite storage. All timestamps are stored as UTC ISO-8601 strings."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS articles (
    id            INTEGER PRIMARY KEY,
    url           TEXT NOT NULL,
    url_norm      TEXT NOT NULL UNIQUE,
    feed          TEXT NOT NULL,
    outlet        TEXT NOT NULL,
    title         TEXT NOT NULL,
    summary       TEXT,
    published_at  TEXT NOT NULL,
    fetched_at    TEXT NOT NULL,
    cluster_id    INTEGER REFERENCES clusters(id)
);
CREATE INDEX IF NOT EXISTS ix_articles_published ON articles(published_at);
CREATE INDEX IF NOT EXISTS ix_articles_cluster ON articles(cluster_id);

-- One cluster = one news event, possibly covered by several outlets.
CREATE TABLE IF NOT EXISTS clusters (
    id            INTEGER PRIMARY KEY,
    title         TEXT NOT NULL,          -- representative headline
    first_seen    TEXT NOT NULL,          -- earliest published_at of members
    triage        TEXT,                   -- NULL | 'relevant' | 'irrelevant'
    extracted     INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_clusters_first_seen ON clusters(first_seen);

CREATE TABLE IF NOT EXISTS events (
    id            INTEGER PRIMARY KEY,
    cluster_id    INTEGER NOT NULL UNIQUE REFERENCES clusters(id),
    event_type    TEXT NOT NULL,
    materiality   INTEGER NOT NULL,
    confidence    TEXT NOT NULL,
    reason        TEXT NOT NULL,
    model         TEXT NOT NULL,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS event_entities (
    id            INTEGER PRIMARY KEY,
    event_id      INTEGER NOT NULL REFERENCES events(id),
    kind          TEXT NOT NULL,          -- 'company' | 'sector'
    name          TEXT NOT NULL,          -- company name as extracted, or sector key
    direction     TEXT NOT NULL,          -- 'bullish' | 'bearish' | 'mixed'
    ticker        TEXT,                   -- NSE symbol, NULL when unresolved
    match_score   REAL
);
CREATE INDEX IF NOT EXISTS ix_entities_event ON event_entities(event_id);

CREATE TABLE IF NOT EXISTS ideas (
    id            INTEGER PRIMARY KEY,
    brief_date    TEXT NOT NULL,          -- IST date of the brief
    created_at    TEXT NOT NULL,
    kind          TEXT NOT NULL,          -- 'stock' | 'sector'
    key           TEXT NOT NULL,          -- NSE symbol or sector key
    display_name  TEXT NOT NULL,
    yf_symbol     TEXT,
    bias          TEXT NOT NULL,          -- 'bullish' | 'bearish'
    confidence    TEXT NOT NULL,
    score         REAL NOT NULL,
    materiality   INTEGER NOT NULL,
    event_type    TEXT NOT NULL,
    reason        TEXT NOT NULL,
    n_sources     INTEGER NOT NULL,
    news_time     TEXT NOT NULL,
    price_at_news REAL,
    entry_price   REAL,                   -- last price when the brief was built
    move_pct      REAL,
    source_urls   TEXT NOT NULL,          -- JSON list of {outlet, title, url}
    UNIQUE (brief_date, kind, key)
);

CREATE TABLE IF NOT EXISTS outcomes (
    idea_id       INTEGER NOT NULL REFERENCES ideas(id),
    horizon       INTEGER NOT NULL,       -- trading days
    entry_date    TEXT NOT NULL,
    entry_price   REAL NOT NULL,          -- open of first session after the idea
    exit_date     TEXT NOT NULL,
    exit_price    REAL NOT NULL,
    ret           REAL NOT NULL,          -- raw stock return
    bench_ret     REAL NOT NULL,          -- Nifty 50 return, same window
    signed_ret    REAL NOT NULL,          -- long if bullish, short if bearish
    excess        REAL NOT NULL,          -- signed (stock - benchmark)
    PRIMARY KEY (idea_id, horizon)
);

CREATE TABLE IF NOT EXISTS fetch_log (
    id            INTEGER PRIMARY KEY,
    feed          TEXT NOT NULL,
    fetched_at    TEXT NOT NULL,
    status        TEXT NOT NULL,          -- 'ok' | 'stale' | 'error'
    n_items       INTEGER NOT NULL,
    n_new         INTEGER NOT NULL,
    detail        TEXT
);
"""


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def parse_iso(s: str) -> datetime:
    return datetime.fromisoformat(s)


def connect(path: Path | str | None = None) -> sqlite3.Connection:
    path = Path(path or config.DB_PATH)
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    return conn
