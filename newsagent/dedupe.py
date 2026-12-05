"""Phase 2: merge duplicate coverage of one story into a cluster.

URL duplicates are already dropped at insert time (articles.url_norm is UNIQUE).
Here near-duplicate headlines inside the lookback window are grouped, so the
same story from four outlets becomes one cluster with four independent sources.
Different wordings of one event that slip through are merged again later, when
ideas are aggregated by ticker.
"""
from __future__ import annotations

import re
import sqlite3
from datetime import timedelta

from rapidfuzz import fuzz

from . import config
from .db import iso, utcnow

_PUNCT_RE = re.compile(r"[^\w\s%.]")
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9&'.-]*")
_FILLER = {"the", "a", "an", "of", "to", "in", "on", "for", "and", "as", "at", "by", "with", "its", "is"}
# Capitalised words that are not names of the story's subject.
_COMMON_CAPS = {
    "q1", "q2", "q3", "q4", "fy", "h1", "h2", "rs", "yoy", "qoq", "ipo", "ceo", "md", "cfo",
    "india", "indian", "govt", "government", "us", "sensex", "nifty", "stock", "stocks",
    "share", "shares", "market", "markets", "the", "a", "an", "why", "how", "what", "who",
    "buy", "sell", "hold", "says", "here", "this", "these", "top", "news", "live", "updates",
    "gdp", "cpi", "wpi", "bps", "gst", "mpc", "crore", "lakh",
}
_PERIOD_RE = re.compile(r"^(fy|q[1-4]fy|h[12]fy|q[1-4]|h[12])\d{0,4}$")  # FY27, Q2FY26
_UP = {"rises", "rise", "jumps", "jump", "gains", "gain", "surges", "surge", "soars", "rallies",
       "climbs", "up", "beats", "upgrade", "upgrades"}
_DOWN = {"falls", "fall", "drops", "drop", "slumps", "slump", "plunges", "tumbles", "slides",
         "declines", "down", "misses", "downgrade", "downgrades"}


def norm_title(title: str) -> str:
    words = _PUNCT_RE.sub(" ", title.lower()).split()
    return " ".join(w for w in words if w not in _FILLER)


def proper_tokens(title: str) -> set[str]:
    """Capitalised words, i.e. likely names: 'HDFC Bank' -> {'hdfc', 'bank'}."""
    out = set()
    for w in _WORD_RE.findall(title):
        lw = w.lower().rstrip(".'")
        if w[0].isupper() and lw not in _COMMON_CAPS and not _PERIOD_RE.match(lw):
            out.add(lw)
    return out


def title_similarity(a: str, b: str) -> float:
    """Fuzzy similarity of two normalised titles, 0-100.

    token_set_ratio scores 100 whenever one title's words are a subset of the
    other's, which wrongly merges short generic headlines ("Sensex falls"), so
    it only counts when the shorter title has at least five words.
    """
    score = fuzz.token_sort_ratio(a, b)
    if min(len(a.split()), len(b.split())) >= 5:
        score = max(score, fuzz.token_set_ratio(a, b))
    return score


def same_story(raw_a: str, raw_b: str, threshold: float) -> bool:
    """Fuzzy text alone merges 'HDFC Bank Q2 profit rises 11%' with the ICICI Bank
    headline of the same shape, so two guards come first: the named subjects must
    overlap, and the headlines must not move in opposite directions."""
    pa, pb = proper_tokens(raw_a), proper_tokens(raw_b)
    if pa and pb and len(pa & pb) / len(pa | pb) < 0.5:
        return False
    a, b = norm_title(raw_a), norm_title(raw_b)
    wa, wb = set(a.split()), set(b.split())
    a_up, a_dn, b_up, b_dn = bool(wa & _UP), bool(wa & _DOWN), bool(wb & _UP), bool(wb & _DOWN)
    if (a_up and not a_dn and b_dn and not b_up) or (a_dn and not a_up and b_up and not b_dn):
        return False
    return title_similarity(a, b) >= threshold


def cluster_articles(conn: sqlite3.Connection, threshold: int | None = None) -> dict:
    threshold = threshold or config.DEDUPE_TITLE_THRESHOLD
    since = iso(utcnow() - timedelta(hours=config.LOOKBACK_HOURS))

    # Existing clusters in the window, with every member title, so a new article
    # can join a story that started in an earlier run.
    members: dict[int, list[str]] = {}
    for row in conn.execute(
        """SELECT c.id, a.title FROM clusters c JOIN articles a ON a.cluster_id = c.id
           WHERE c.first_seen >= ?""",
        (since,),
    ):
        members.setdefault(row["id"], []).append(row["title"])

    pending = conn.execute(
        """SELECT id, title, published_at FROM articles
           WHERE cluster_id IS NULL AND published_at >= ? ORDER BY published_at""",
        (since,),
    ).fetchall()

    joined = created = 0
    for art in pending:
        title = art["title"]
        nt = norm_title(title)
        best_id, best_score = None, 0.0
        for cid, titles in members.items():
            for t in titles:
                if not same_story(title, t, threshold):
                    continue
                score = title_similarity(nt, norm_title(t))
                if score > best_score:
                    best_id, best_score = cid, score
        if best_id is not None:
            conn.execute("UPDATE articles SET cluster_id = ? WHERE id = ?", (best_id, art["id"]))
            conn.execute(
                "UPDATE clusters SET first_seen = MIN(first_seen, ?) WHERE id = ?",
                (art["published_at"], best_id),
            )
            members[best_id].append(title)
            joined += 1
        else:
            cur = conn.execute(
                "INSERT INTO clusters (title, first_seen) VALUES (?, ?)",
                (art["title"], art["published_at"]),
            )
            cid = cur.lastrowid
            conn.execute("UPDATE articles SET cluster_id = ? WHERE id = ?", (cid, art["id"]))
            members[cid] = [title]
            created += 1
    conn.commit()
    return {"articles": len(pending), "new_clusters": created, "joined_existing": joined}
