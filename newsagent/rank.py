"""Phase 5: group extracted events by ticker and by sector, then rank.

Each event contributes  sign(direction) x materiality x confidence weight  to
every stock or sector it names. A stock's net is the sum over its events (the
strongest per event type and direction); the score scales |net| up by how many
independent outlets covered those events. Conflicting stories reduce the net
and lower the stated confidence.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import timedelta

from . import config, sectors
from .db import iso, utcnow

CONF_WEIGHT = {"low": 0.6, "medium": 1.0, "high": 1.3}
CONF_LEVELS = ["low", "medium", "high"]
SIGN = {"bullish": 1, "bearish": -1, "mixed": 0}


@dataclass
class Idea:
    kind: str  # 'stock' | 'sector'
    key: str  # NSE symbol or sector key
    display_name: str
    yf_symbol: str | None
    bias: str
    confidence: str
    score: float
    materiality: int
    event_type: str
    reason: str
    n_sources: int
    news_time: str  # UTC ISO, earliest coverage of the contributing stories
    n_events: int
    n_conflicting: int
    sources: list[dict] = field(default_factory=list)  # [{outlet, title, url}]
    # filled in by prices.add_price_context
    price_at_news: float | None = None
    entry_price: float | None = None
    move_pct: float | None = None
    priced_in: bool = False


def _weight(r) -> float:
    return r["materiality"] * CONF_WEIGHT[r["confidence"]]


def _contributions(conn: sqlite3.Connection, since: str) -> list[sqlite3.Row]:
    return conn.execute(
        """SELECT e.id AS event_id, e.cluster_id, e.event_type, e.materiality, e.confidence,
                  e.reason, c.first_seen, ee.kind, ee.name, ee.direction, ee.ticker
           FROM event_entities ee
           JOIN events e ON e.id = ee.event_id
           JOIN clusters c ON c.id = e.cluster_id
           WHERE c.first_seen >= ? AND (ee.kind = 'sector' OR ee.ticker IS NOT NULL)""",
        (since,),
    ).fetchall()


def _articles(conn: sqlite3.Connection, cluster_ids: set[int]) -> list[sqlite3.Row]:
    if not cluster_ids:
        return []
    marks = ",".join("?" * len(cluster_ids))
    return conn.execute(
        f"SELECT cluster_id, outlet, title, url FROM articles WHERE cluster_id IN ({marks}) ORDER BY published_at",
        tuple(cluster_ids),
    ).fetchall()


def build_ideas(conn: sqlite3.Connection, company_names: dict[str, str] | None = None,
                since: str | None = None) -> list[Idea]:
    since = since or iso(utcnow() - timedelta(hours=config.LOOKBACK_HOURS))
    company_names = company_names or {}
    groups: dict[tuple[str, str], list[sqlite3.Row]] = {}
    for r in _contributions(conn, since):
        key = ("stock", r["ticker"]) if r["kind"] == "company" else ("sector", r["name"])
        groups.setdefault(key, []).append(r)

    ideas: list[Idea] = []
    for (kind, key), rows in groups.items():
        # One event naming the same company twice counts once.
        rows = list({r["event_id"]: r for r in rows}.values())
        # Stories of the same type and direction on one name are usually the same
        # news worded differently by different outlets (headline dedupe misses
        # some), so only the strongest of them adds to the score.
        strongest: dict[tuple[str, str], sqlite3.Row] = {}
        for r in rows:
            k = (r["event_type"], r["direction"])
            if k not in strongest or _weight(r) > _weight(strongest[k]):
                strongest[k] = r
        net = sum(SIGN[r["direction"]] * _weight(r) for r in strongest.values())
        if abs(net) < 1e-9:
            continue
        bias = "bullish" if net > 0 else "bearish"
        bias_sign = 1 if net > 0 else -1
        agreeing = [r for r in rows if SIGN[r["direction"]] == bias_sign]
        conflicting = [r for r in rows if SIGN[r["direction"]] == -bias_sign]
        lead = max(agreeing, key=lambda r: (_weight(r), r["first_seen"]))

        cluster_ids = {r["cluster_id"] for r in agreeing}
        arts = _articles(conn, cluster_ids)
        outlets = {a["outlet"] for a in arts}
        seen, sources = set(), []
        lead_first = sorted(arts, key=lambda a: a["cluster_id"] != lead["cluster_id"])
        for a in lead_first:
            if a["url"] not in seen:
                seen.add(a["url"])
                sources.append({"outlet": a["outlet"], "title": a["title"], "url": a["url"]})

        conf = lead["confidence"]
        if conflicting:
            conf = CONF_LEVELS[max(0, CONF_LEVELS.index(conf) - 1)]
        reason = lead["reason"]
        if len(agreeing) > 1:
            reason += f" (+{len(agreeing) - 1} related {'story' if len(agreeing) == 2 else 'stories'})"

        if kind == "stock":
            name = company_names.get(key) or lead["name"]
            yf_sym = f"{key}.NS"
        else:
            name = sectors.display_name(key)
            yf_sym = sectors.yf_symbol(key)

        ideas.append(Idea(
            kind=kind, key=key, display_name=name, yf_symbol=yf_sym, bias=bias, confidence=conf,
            score=round(abs(net) * (1 + 0.25 * (max(len(outlets), 1) - 1)), 2),
            materiality=lead["materiality"], event_type=lead["event_type"], reason=reason,
            n_sources=len(outlets), news_time=min(r["first_seen"] for r in agreeing),
            n_events=len(agreeing), n_conflicting=len(conflicting), sources=sources[:6],
        ))
    ideas.sort(key=lambda i: (-i.score, i.news_time))
    return ideas


def top_ideas(ideas: list[Idea]) -> tuple[list[Idea], list[Idea]]:
    stocks = [i for i in ideas if i.kind == "stock"][: config.TOP_STOCK_IDEAS]
    secs = [i for i in ideas if i.kind == "sector"][: config.TOP_SECTOR_IDEAS]
    return stocks, secs
