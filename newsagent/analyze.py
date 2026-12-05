"""Phases 3-4 orchestration: triage -> extraction -> ticker resolution, stored in SQLite."""
from __future__ import annotations

import logging
import sqlite3
from datetime import timedelta

import anthropic
import requests

from . import config, llm
from .db import iso, utcnow
from .tickers import Resolver

log = logging.getLogger(__name__)


def _chunks(seq: list, n: int):
    for i in range(0, len(seq), n):
        yield seq[i : i + n]


class _StopCalls(Exception):
    """Rate limited after the SDK's own retries: stop calling, keep what we have."""


def _call(fn, *args):
    """Run one model batch. Returns None when the batch should be skipped.

    Configuration problems (bad key, no access, invalid request) propagate and
    stop the run; transient server/network failures skip just this batch.
    """
    try:
        return fn(*args)
    except (llm.LLMError, ValueError, KeyError, TypeError) as exc:
        log.warning("Model batch skipped: %s: %s", type(exc).__name__, exc)
    except anthropic.RateLimitError as exc:
        raise _StopCalls(str(exc)) from exc
    except (anthropic.AuthenticationError, anthropic.PermissionDeniedError,
            anthropic.BadRequestError, anthropic.NotFoundError):
        raise
    except anthropic.APIStatusError as exc:
        log.warning("Model batch skipped after retries: HTTP %s (request %s)", exc.status_code,
                    getattr(exc, "request_id", None))
    except anthropic.APIConnectionError as exc:
        log.warning("Model batch skipped: network error %s", exc)
    except requests.Timeout:
        log.warning("Model batch skipped: Ollama took longer than %ss", config.OLLAMA_TIMEOUT)
    return None


def _window_start() -> str:
    return iso(utcnow() - timedelta(hours=config.LOOKBACK_HOURS))


def run_triage(conn: sqlite3.Connection, backend, limit: int) -> dict:
    rows = conn.execute(
        """SELECT c.id, c.title, (SELECT summary FROM articles a WHERE a.cluster_id = c.id
                                    ORDER BY length(summary) DESC LIMIT 1) AS summary
           FROM clusters c WHERE c.triage IS NULL AND c.first_seen >= ?
           ORDER BY c.first_seen DESC LIMIT ?""",
        (_window_start(), limit),
    ).fetchall()
    stats = {"checked": 0, "relevant": 0, "failed_batches": 0}
    batches = list(_chunks([dict(r) for r in rows], config.TRIAGE_BATCH))
    for n, batch in enumerate(batches, 1):
        log.info("Triage batch %d/%d (%d stories)", n, len(batches), len(batch))
        decisions = _call(llm.triage, backend, batch)
        if decisions is None:
            stats["failed_batches"] += 1
            continue
        for cid, relevant in decisions.items():
            conn.execute(
                "UPDATE clusters SET triage = ? WHERE id = ?",
                ("relevant" if relevant else "irrelevant", cid),
            )
            stats["checked"] += 1
            stats["relevant"] += int(relevant)
        conn.commit()
    return stats


def source_text(conn: sqlite3.Connection, cluster_id: int) -> str:
    """Every headline and summary of a story, joined: what the model was shown."""
    rows = conn.execute("SELECT title, summary FROM articles WHERE cluster_id = ?", (cluster_id,))
    return " ".join(f"{r['title']} {r['summary'] or ''}" for r in rows)


def _cluster_payload(conn: sqlite3.Connection, cluster_id: int) -> dict:
    arts = conn.execute(
        "SELECT outlet, title, summary FROM articles WHERE cluster_id = ? ORDER BY published_at",
        (cluster_id,),
    ).fetchall()
    return {"id": cluster_id, "articles": [dict(a) for a in arts]}


def store_event(conn: sqlite3.Connection, ev: dict, resolver: Resolver, model: str) -> dict:
    """Insert one extracted event and its entities; resolve company tickers."""
    stats = {"companies": 0, "resolved": 0, "sectors": 0, "not_in_source": 0}
    conn.execute("UPDATE clusters SET extracted = 1 WHERE id = ?", (ev["cluster_id"],))
    # Re-extraction of a cluster replaces its earlier event, even when the new
    # answer is "not relevant".
    conn.execute(
        "DELETE FROM event_entities WHERE event_id IN (SELECT id FROM events WHERE cluster_id = ?)",
        (ev["cluster_id"],),
    )
    conn.execute("DELETE FROM events WHERE cluster_id = ?", (ev["cluster_id"],))
    if not ev["market_relevant"]:
        return stats

    # A company the articles never name is a model invention (e.g. "Zomato" for
    # a Swiggy story, or "HDFC Bank" for "bank stocks rise"): drop it.
    source = source_text(conn, ev["cluster_id"])
    companies = []
    for comp in ev["companies"]:
        match = resolver.resolve(comp["name"])
        if resolver.mentioned(source, comp["name"], match):
            companies.append((comp, match))
        else:
            stats["not_in_source"] += 1
            log.info("Company not named in the articles, dropped: %r", comp["name"])
    sectors = list({s["sector"]: s for s in ev["sectors"]}.values())
    if not (companies or sectors):
        return stats

    cur = conn.execute(
        """INSERT INTO events
           (cluster_id, event_type, materiality, confidence, reason, model, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (ev["cluster_id"], ev["event_type"], int(ev["materiality"]), ev["confidence"],
         ev["reason"].strip(), model, iso(utcnow())),
    )
    event_id = cur.lastrowid
    for comp, match in companies:
        conn.execute(
            """INSERT INTO event_entities (event_id, kind, name, direction, ticker, match_score)
               VALUES (?, 'company', ?, ?, ?, ?)""",
            (event_id, comp["name"], comp["direction"],
             match.symbol if match else None, match.score if match else None),
        )
        stats["companies"] += 1
        if match:
            stats["resolved"] += 1
        else:
            log.info("Unresolved company dropped: %r", comp["name"])
    for sec in sectors:
        conn.execute(
            """INSERT INTO event_entities (event_id, kind, name, direction) VALUES (?, 'sector', ?, ?)""",
            (event_id, sec["sector"], sec["direction"]),
        )
        stats["sectors"] += 1
    return stats


def run_extraction(conn: sqlite3.Connection, backend, resolver: Resolver, limit: int) -> dict:
    ids = [
        r["id"]
        for r in conn.execute(
            """SELECT id FROM clusters WHERE triage = 'relevant' AND extracted = 0 AND first_seen >= ?
               ORDER BY first_seen DESC LIMIT ?""",
            (_window_start(), limit),
        )
    ]
    stats = {"clusters": len(ids), "events": 0, "companies": 0, "resolved": 0, "sectors": 0,
             "not_in_source": 0, "failed_batches": 0}
    batches = list(_chunks(ids, config.EXTRACT_BATCH))
    for n, batch_ids in enumerate(batches, 1):
        log.info("Extraction batch %d/%d (%d stories)", n, len(batches), len(batch_ids))
        payload = [_cluster_payload(conn, cid) for cid in batch_ids]
        events = _call(llm.extract, backend, payload)
        if events is None:
            stats["failed_batches"] += 1
            continue
        for ev in events:
            s = store_event(conn, ev, resolver, backend.model_for("extract"))
            stats["events"] += int(s["companies"] + s["sectors"] > 0)
            for k in ("companies", "resolved", "sectors", "not_in_source"):
                stats[k] += s[k]
        conn.commit()
    return stats


def analyze(conn: sqlite3.Connection, backend=None, resolver: Resolver | None = None,
            limit: int | None = None) -> dict:
    backend = backend or llm.make_backend()
    resolver = resolver or Resolver()
    out: dict = {"backend": backend.model_for("extract")}
    try:
        out["triage"] = run_triage(conn, backend, config.MAX_TRIAGE_PER_RUN)
        out["extraction"] = run_extraction(conn, backend, resolver, limit or config.MAX_CLUSTERS_PER_RUN)
    except _StopCalls as exc:
        log.warning("Rate limited; stopping model calls for this run: %s", exc)
        out["stopped"] = "rate limited - remaining stories are picked up next run"
    return out
