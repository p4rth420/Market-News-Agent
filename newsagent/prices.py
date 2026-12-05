"""Phase 6: price context with yfinance daily bars (NSE symbols take a .NS suffix).

"Move since the news" = last available price vs the close of the last NSE
session that ended before the story first appeared. News that broke after the
latest close shows 0% (not yet traded). Daily bars keep this simple and
reliable; intraday precision is out of scope for a pre-market brief.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta

import pandas as pd
import yfinance as yf

from . import config
from .db import parse_iso

log = logging.getLogger(__name__)

SESSION_OPEN = time(9, 15)
SESSION_CLOSE = time(15, 30)


def session_close(d: date) -> datetime:
    return datetime.combine(d, SESSION_CLOSE, tzinfo=config.IST)


def session_open(d: date) -> datetime:
    return datetime.combine(d, SESSION_OPEN, tzinfo=config.IST)


def fetch_history(symbols: list[str], start: date | None = None, period: str = "2mo") -> dict[str, pd.DataFrame]:
    """symbol -> DataFrame[Open, Close] indexed by session date. Missing symbols are omitted."""
    symbols = sorted({s for s in symbols if s})
    if not symbols:
        return {}
    kwargs = dict(interval="1d", group_by="ticker", auto_adjust=False, progress=False, threads=True)
    if start:
        raw = yf.download(symbols, start=start.isoformat(), **kwargs)
    else:
        raw = yf.download(symbols, period=period, **kwargs)
    out: dict[str, pd.DataFrame] = {}
    for s in symbols:
        try:
            df = raw[s] if isinstance(raw.columns, pd.MultiIndex) else raw
            df = df[["Open", "Close"]].dropna()
        except KeyError:
            continue
        if df.empty:
            log.warning("No price data for %s", s)
            continue
        df.index = pd.to_datetime(df.index).date
        out[s] = df
    return out


def close_before(df: pd.DataFrame, when: datetime) -> float | None:
    """Close of the last session that had closed by `when`."""
    eligible = [d for d in df.index if session_close(d) <= when]
    return float(df.loc[eligible[-1], "Close"]) if eligible else None


def add_price_context(ideas: list, history: dict[str, pd.DataFrame] | None = None) -> None:
    if history is None:
        history = fetch_history([i.yf_symbol for i in ideas if i.yf_symbol])
    for idea in ideas:
        df = history.get(idea.yf_symbol) if idea.yf_symbol else None
        if df is None or df.empty:
            continue
        idea.entry_price = float(df["Close"].iloc[-1])
        idea.price_at_news = close_before(df, parse_iso(idea.news_time))
        if idea.price_at_news:
            idea.move_pct = round((idea.entry_price / idea.price_at_news - 1) * 100, 2)
            signed = idea.move_pct if idea.bias == "bullish" else -idea.move_pct
            idea.priced_in = signed >= config.PRICED_IN_PCT
