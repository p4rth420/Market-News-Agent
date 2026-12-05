"""Phase 8: did the ideas beat the Nifty 50 after they were published?

Entry is the OPEN of the first NSE session starting after the idea was logged
(a pre-market brief enters at that morning's open). The h-day exit is the CLOSE
of the h-th session counted from entry, so 1-day = entry day open -> close.
Bullish ideas are scored long, bearish ideas short; `excess` is the signed
return minus the signed Nifty 50 return over the same sessions, i.e. a
market-neutral pair. Only completed sessions are used.
"""
from __future__ import annotations

import logging
import math
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

from . import config, prices
from .db import parse_iso

log = logging.getLogger(__name__)


def _completed_sessions(df: pd.DataFrame, now: datetime) -> pd.DataFrame:
    return df[[prices.session_close(d) <= now for d in df.index]]


def forward_returns(df: pd.DataFrame, bench: pd.DataFrame, logged_at: datetime, bias: str,
                    horizons=config.HORIZONS, now: datetime | None = None) -> list[dict]:
    now = now or datetime.now(config.IST)
    df = _completed_sessions(df, now)
    sessions = [d for d in df.index if prices.session_open(d) >= logged_at]
    if not sessions:
        return []
    entry_date = sessions[0]
    if entry_date not in bench.index:
        return []
    entry = float(df.loc[entry_date, "Open"])
    bench_entry = float(bench.loc[entry_date, "Open"])
    sign = 1 if bias == "bullish" else -1
    out = []
    for h in horizons:
        if len(sessions) < h:
            break
        exit_date = sessions[h - 1]
        if exit_date not in bench.index:
            continue
        exit_px = float(df.loc[exit_date, "Close"])
        ret = exit_px / entry - 1
        bench_ret = float(bench.loc[exit_date, "Close"]) / bench_entry - 1
        out.append({
            "horizon": h, "entry_date": entry_date.isoformat(), "entry_price": entry,
            "exit_date": exit_date.isoformat(), "exit_price": exit_px, "ret": ret,
            "bench_ret": bench_ret, "signed_ret": sign * ret, "excess": sign * (ret - bench_ret),
        })
    return out


def update_outcomes(conn: sqlite3.Connection) -> dict:
    """Fill in every horizon that has completed since the last run."""
    max_h = max(config.HORIZONS)
    ideas = conn.execute(
        """SELECT i.id, i.yf_symbol, i.bias, i.created_at FROM ideas i
           WHERE i.yf_symbol IS NOT NULL
             AND (SELECT COUNT(*) FROM outcomes o WHERE o.idea_id = i.id) < ?""",
        (len(config.HORIZONS),),
    ).fetchall()
    if not ideas:
        return {"ideas_checked": 0, "outcomes_added": 0}
    start = min(parse_iso(r["created_at"]) for r in ideas).astimezone(config.IST).date() - timedelta(days=5)
    symbols = sorted({r["yf_symbol"] for r in ideas} | {config.BENCHMARK_SYMBOL})
    hist = prices.fetch_history(symbols, start=start)
    bench = hist.get(config.BENCHMARK_SYMBOL)
    if bench is None:
        raise RuntimeError("Could not download Nifty 50 history")
    added = 0
    for r in ideas:
        df = hist.get(r["yf_symbol"])
        if df is None:
            continue
        logged_at = parse_iso(r["created_at"]).astimezone(config.IST)
        for o in forward_returns(df, bench, logged_at, r["bias"], horizons=config.HORIZONS):
            cur = conn.execute(
                """INSERT OR IGNORE INTO outcomes (idea_id, horizon, entry_date, entry_price, exit_date,
                       exit_price, ret, bench_ret, signed_ret, excess) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (r["id"], o["horizon"], o["entry_date"], o["entry_price"], o["exit_date"],
                 o["exit_price"], o["ret"], o["bench_ret"], o["signed_ret"], o["excess"]),
            )
            added += cur.rowcount
    conn.commit()
    log.info("Checked %d ideas (max horizon %d)", len(ideas), max_h)
    return {"ideas_checked": len(ideas), "outcomes_added": added}


def outcomes_frame(conn: sqlite3.Connection) -> pd.DataFrame:
    return pd.read_sql_query(
        """SELECT i.id AS idea_id, i.brief_date, i.created_at, i.kind, i.key, i.display_name, i.bias,
                  i.confidence, i.materiality, i.event_type, i.n_sources, i.move_pct AS move_before_pct,
                  o.horizon, o.entry_date, o.entry_price, o.exit_date, o.exit_price,
                  o.ret, o.bench_ret, o.signed_ret, o.excess
           FROM outcomes o JOIN ideas i ON i.id = o.idea_id ORDER BY i.created_at, o.horizon""",
        conn,
    )


def _stats(g: pd.DataFrame) -> pd.Series:
    n = len(g)
    mean = g["excess"].mean()
    sd = g["excess"].std(ddof=1) if n > 1 else float("nan")
    t = mean / (sd / math.sqrt(n)) if n > 1 and sd and sd > 0 else float("nan")
    return pd.Series(dtype=object, data={
        "n": int(n),
        "mean_signed_ret_%": round(100 * g["signed_ret"].mean(), 2),
        "mean_excess_%": round(100 * mean, 2),
        "hit_rate_%": round(100 * (g["excess"] > 0).mean(), 1),
        "t_stat": round(t, 2) if not math.isnan(t) else float("nan"),
    })


def summarize(df: pd.DataFrame) -> str:
    if df.empty:
        return "No completed outcomes yet. Ideas need at least one full trading session after they are logged."
    lines = [
        "Excess = signed return minus signed Nifty 50 return over the same sessions (long bullish, short bearish).",
        "Treat results as provisional while n is small: |t| below ~2 is indistinguishable from noise.",
        "",
        "By horizon (trading days):",
        df.groupby("horizon").apply(_stats, include_groups=False).to_string(),
    ]
    for col in ("confidence", "event_type", "materiality", "kind", "bias"):
        lines += ["", f"By {col}:", df.groupby(["horizon", col]).apply(_stats, include_groups=False).to_string()]
    return "\n".join(lines)


def export_csv(df: pd.DataFrame, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(path, index=False)
    return path
