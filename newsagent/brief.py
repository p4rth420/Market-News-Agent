"""Phases 5-7 orchestration: rank, add prices, log ideas, write and deliver the brief."""
from __future__ import annotations

import json
import logging
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from . import config, deliver, prices, rank, report
from .db import iso, utcnow
from .tickers import load_equity_list

log = logging.getLogger(__name__)


def _run_warnings(conn: sqlite3.Connection, since: str) -> list[str]:
    warnings = []
    last = conn.execute("SELECT MAX(fetched_at) AS t FROM fetch_log").fetchone()["t"]
    if last:
        for r in conn.execute(
            "SELECT feed, status, detail FROM fetch_log WHERE fetched_at = ? AND status != 'ok'", (last,)
        ):
            warnings.append(f"Feed {r['feed']} {r['status']}: {r['detail']}")
    n_unresolved = conn.execute(
        """SELECT COUNT(*) FROM event_entities ee JOIN events e ON e.id = ee.event_id
           JOIN clusters c ON c.id = e.cluster_id
           WHERE ee.kind = 'company' AND ee.ticker IS NULL AND c.first_seen >= ?""",
        (since,),
    ).fetchone()[0]
    if n_unresolved:
        warnings.append(f"{n_unresolved} company mention(s) could not be matched to an NSE symbol and were dropped")
    n_pending = conn.execute(
        "SELECT COUNT(*) FROM clusters WHERE first_seen >= ? AND (triage IS NULL OR (triage='relevant' AND extracted=0))",
        (since,),
    ).fetchone()[0]
    if n_pending:
        warnings.append(f"{n_pending} stories not yet analysed (cost cap or failed batches)")
    return warnings


def log_ideas(conn: sqlite3.Connection, brief_date: str, ideas: list[rank.Idea]) -> int:
    """Store ideas before any outcome is known. Re-running a brief the same day keeps
    the first-logged entry (time and price) so evaluation cannot be improved by hindsight."""
    now = iso(utcnow())
    new = 0
    for i in ideas:
        cur = conn.execute(
            """INSERT INTO ideas (brief_date, created_at, kind, key, display_name, yf_symbol, bias,
                   confidence, score, materiality, event_type, reason, n_sources, news_time,
                   price_at_news, entry_price, move_pct, source_urls)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT (brief_date, kind, key) DO NOTHING""",
            (brief_date, now, i.kind, i.key, i.display_name, i.yf_symbol, i.bias, i.confidence,
             i.score, i.materiality, i.event_type, i.reason, i.n_sources, i.news_time,
             i.price_at_news, i.entry_price, i.move_pct, json.dumps(i.sources)),
        )
        new += cur.rowcount
    conn.commit()
    return new


def build_brief(conn: sqlite3.Connection, send: bool = True, with_prices: bool = True) -> dict:
    now_ist = datetime.now(config.IST)
    since = iso(utcnow() - timedelta(hours=config.LOOKBACK_HOURS))
    try:
        names = load_equity_list()
    except FileNotFoundError:
        names = {}
    ideas = rank.build_ideas(conn, company_names=names, since=since)
    stocks, secs = rank.top_ideas(ideas)
    if with_prices and (stocks or secs):
        prices.add_price_context(stocks + secs)

    row = conn.execute(
        """SELECT COUNT(DISTINCT c.id) AS n, COUNT(DISTINCT a.outlet) AS o
           FROM clusters c JOIN articles a ON a.cluster_id = c.id
           WHERE c.first_seen >= ? AND c.triage = 'relevant'""",
        (since,),
    ).fetchone()
    meta = report.BriefMeta(
        generated_at=now_ist, n_stories=row["n"], n_outlets=row["o"],
        lookback_hours=config.LOOKBACK_HOURS, warnings=_run_warnings(conn, since),
    )
    md = report.to_markdown(meta, stocks, secs)
    html_body = report.to_html(meta, stocks, secs)

    config.REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    stem = Path(config.REPORTS_DIR) / f"brief-{now_ist:%Y-%m-%d}"
    stem.with_suffix(".md").write_text(md, encoding="utf-8")
    stem.with_suffix(".html").write_text(html_body, encoding="utf-8")

    logged = log_ideas(conn, f"{now_ist:%Y-%m-%d}", stocks + secs)
    delivery = (
        deliver.deliver(f"Morning brief {now_ist:%d %b %Y}", html_body, md, report.to_telegram(meta, stocks, secs))
        if send else ["Delivery skipped (--no-send)"]
    )
    return {
        "stocks": len(stocks), "sectors": len(secs), "logged_new": logged,
        "markdown": str(stem.with_suffix(".md")), "html": str(stem.with_suffix(".html")),
        "delivery": delivery,
    }
