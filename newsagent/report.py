"""Phase 7: render the daily brief as Markdown (file), HTML (email) and Telegram HTML."""
from __future__ import annotations

import html
from dataclasses import dataclass, field
from datetime import datetime

from . import config
from .db import parse_iso
from .rank import Idea

DISCLAIMER = (
    "Research ideas from public news, not investment advice. Public news is usually priced in "
    "within minutes; read the sources before acting."
)


@dataclass
class BriefMeta:
    generated_at: datetime  # IST
    n_stories: int
    n_outlets: int
    lookback_hours: int
    warnings: list[str] = field(default_factory=list)


def _fmt_time(iso_utc: str) -> str:
    return parse_iso(iso_utc).astimezone(config.IST).strftime("%d %b %H:%M IST")


def _fmt_price(p: float | None) -> str:
    return "—" if p is None else f"{p:,.2f}"


def _move_line(i: Idea) -> str:
    if i.yf_symbol is None:
        return "Price since news: no index proxy for this sector"
    if i.move_pct is None:
        return "Price since news: unavailable"
    line = f"Price since news: {i.move_pct:+.2f}% ({_fmt_price(i.price_at_news)} → {_fmt_price(i.entry_price)})"
    if i.priced_in:
        line += " — already moved its way, may be priced in"
    elif i.move_pct == 0:
        line += " — not traded since the news"
    return line


def _label(i: Idea) -> str:
    return f"{i.display_name} ({i.key})" if i.kind == "stock" else i.display_name


def _tag(i: Idea) -> str:
    extra = f", {i.n_conflicting} conflicting" if i.n_conflicting else ""
    return (f"{i.bias.upper()} · {i.confidence} confidence · materiality {i.materiality}/5 · "
            f"{i.event_type.replace('_', ' ')} · {i.n_sources} outlet{'s' if i.n_sources != 1 else ''}{extra}")


def _title(meta: BriefMeta) -> str:
    return f"Morning brief — {meta.generated_at:%a %d %b %Y}"


def _summary(meta: BriefMeta, stocks: list[Idea], secs: list[Idea]) -> str:
    return (f"{len(stocks)} stock and {len(secs)} sector ideas from {meta.n_stories} market stories "
            f"({meta.n_outlets} outlets, last {meta.lookback_hours} h). Generated {meta.generated_at:%H:%M IST}.")


# ---- Markdown ---------------------------------------------------------------

def to_markdown(meta: BriefMeta, stocks: list[Idea], secs: list[Idea]) -> str:
    out = [f"# {_title(meta)}", "", _summary(meta, stocks, secs), "", f"_{DISCLAIMER}_", ""]
    for heading, items in (("Stock ideas", stocks), ("Sector ideas", secs)):
        out += [f"## {heading}", ""]
        if not items:
            out += ["None today.", ""]
        for n, i in enumerate(items, 1):
            out += [
                f"### {n}. {_label(i)}",
                f"**{_tag(i)}**  ",
                f"{i.reason}  ",
                f"{_move_line(i)}  ",
                f"First reported {_fmt_time(i.news_time)}  ",
                "Sources: " + " · ".join(f"[{s['outlet']}: {s['title']}]({s['url']})" for s in i.sources),
                "",
            ]
    if meta.warnings:
        out += ["## Run notes", ""] + [f"- {w}" for w in meta.warnings] + [""]
    return "\n".join(out)


# ---- HTML (email) -------------------------------------------------------------

def to_html(meta: BriefMeta, stocks: list[Idea], secs: list[Idea]) -> str:
    e = html.escape
    color = {"bullish": "#1a7f37", "bearish": "#c0362c"}
    parts = [
        "<!DOCTYPE html><html><head><meta charset='utf-8'>",
        f"<title>{e(_title(meta))}</title></head>",
        "<body style='font-family:-apple-system,Segoe UI,Roboto,Arial,sans-serif;max-width:720px;"
        "margin:0 auto;padding:16px;color:#1f2328;line-height:1.45'>",
        f"<h1 style='font-size:22px;margin:0 0 4px'>{e(_title(meta))}</h1>",
        f"<p style='margin:0 0 4px;color:#57606a'>{e(_summary(meta, stocks, secs))}</p>",
        f"<p style='margin:0 0 16px;color:#57606a;font-size:13px'><i>{e(DISCLAIMER)}</i></p>",
    ]
    for heading, items in (("Stock ideas", stocks), ("Sector ideas", secs)):
        parts.append(f"<h2 style='font-size:18px;border-bottom:1px solid #d0d7de;padding-bottom:4px'>{heading}</h2>")
        if not items:
            parts.append("<p>None today.</p>")
        for n, i in enumerate(items, 1):
            links = " · ".join(
                f"<a href='{e(s['url'])}' style='color:#0969da'>{e(s['outlet'])}: {e(s['title'])}</a>" for s in i.sources
            )
            warn = "color:#9a6700;font-weight:600" if i.priced_in else "color:#57606a"
            parts += [
                "<div style='margin:0 0 14px'>",
                f"<div style='font-weight:600'>{n}. {e(_label(i))}</div>",
                f"<div style='font-size:13px;color:{color[i.bias]};font-weight:600'>{e(_tag(i))}</div>",
                f"<div>{e(i.reason)}</div>",
                f"<div style='font-size:13px;{warn}'>{e(_move_line(i))}</div>",
                f"<div style='font-size:13px;color:#57606a'>First reported {e(_fmt_time(i.news_time))}</div>",
                f"<div style='font-size:13px'>{links}</div>",
                "</div>",
            ]
    if meta.warnings:
        parts.append("<h2 style='font-size:16px'>Run notes</h2><ul>")
        parts += [f"<li>{e(w)}</li>" for w in meta.warnings]
        parts.append("</ul>")
    parts.append("</body></html>")
    return "\n".join(parts)


# ---- Telegram (HTML parse mode: b, i, a only) ---------------------------------

def to_telegram(meta: BriefMeta, stocks: list[Idea], secs: list[Idea]) -> str:
    e = html.escape
    lines = [f"<b>{e(_title(meta))}</b>", e(_summary(meta, stocks, secs)), f"<i>{e(DISCLAIMER)}</i>", ""]
    for heading, items in (("Stock ideas", stocks), ("Sector ideas", secs)):
        lines.append(f"<b>{heading}</b>")
        if not items:
            lines.append("None today.")
        for n, i in enumerate(items, 1):
            arrow = "▲" if i.bias == "bullish" else "▼"
            links = " · ".join(f"<a href=\"{e(s['url'])}\">{e(s['outlet'])}</a>" for s in i.sources[:4])
            lines += [
                f"{n}. {arrow} <b>{e(_label(i))}</b>",
                e(_tag(i)),
                e(i.reason),
                e(_move_line(i)),
                links,
                "",
            ]
    if meta.warnings:
        lines += ["<b>Run notes</b>"] + [f"• {e(w)}" for w in meta.warnings]
    return "\n".join(lines)
