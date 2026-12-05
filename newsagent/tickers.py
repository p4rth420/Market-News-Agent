"""Phase 4: map company names to NSE symbols from a lookup table, never from model memory.

Order of resolution:
  1. alias table (data/aliases.csv): short names and brands ("SBI", "L&T", "Airtel")
  2. exact match on the normalised official name from NSE's EQUITY_L.csv
  3. fuzzy match on that name, accepted only when it is strong and unambiguous
Anything else is dropped (returns None), never guessed.
"""
from __future__ import annotations

import csv
import logging
import re
from dataclasses import dataclass
from pathlib import Path

import requests
from rapidfuzz import fuzz, process

from . import config

log = logging.getLogger(__name__)

_SUFFIXES = {
    "limited", "ltd", "the", "india", "co", "company", "corporation", "corp",
    "inc", "plc", "private", "pvt", "and", "industries",
}
_NON_ALNUM = re.compile(r"[^a-z0-9 ]+")


def norm_name(name: str) -> str:
    s = name.lower().replace("&", " and ").replace("'", "")
    s = _NON_ALNUM.sub(" ", s)
    words = [w for w in s.split() if w not in _SUFFIXES]
    return " ".join(words)


@dataclass
class Match:
    symbol: str
    company: str
    score: float
    method: str  # 'alias' | 'exact' | 'fuzzy'


def download_equity_list(path: Path | None = None) -> Path:
    path = path or config.NSE_LIST_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    resp = requests.get(config.NSE_EQUITY_LIST_URL, headers=config.HTTP_HEADERS, timeout=60)
    resp.raise_for_status()
    if not resp.text.lstrip().upper().startswith("SYMBOL"):
        raise RuntimeError("NSE returned something other than the equity list CSV")
    path.write_bytes(resp.content)
    return path


def load_equity_list(path: Path | None = None) -> dict[str, str]:
    """symbol -> official company name, EQ/BE/BZ series only."""
    path = path or config.NSE_LIST_PATH
    if not path.exists():
        raise FileNotFoundError(f"{path} missing - run `python -m newsagent setup` first")
    out: dict[str, str] = {}
    with path.open(newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            row = {k.strip(): (v or "").strip() for k, v in row.items() if k}
            if row.get("SERIES") in {"EQ", "BE", "BZ"}:
                out[row["SYMBOL"]] = row["NAME OF COMPANY"]
    return out


def load_aliases(path: Path | None = None) -> dict[str, str]:
    """normalised alias -> symbol."""
    path = path or config.ALIASES_PATH
    out: dict[str, str] = {}
    if not path.exists():
        return out
    with path.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            alias, symbol = (row.get("alias") or "").strip(), (row.get("symbol") or "").strip()
            if alias and symbol and not alias.startswith("#"):
                out[norm_name(alias)] = symbol
    return out


class Resolver:
    def __init__(
        self,
        equities: dict[str, str] | None = None,
        aliases: dict[str, str] | None = None,
        threshold: int = config.TICKER_MATCH_THRESHOLD,
        margin: int = config.TICKER_MATCH_MARGIN,
    ):
        self.equities = equities if equities is not None else load_equity_list()
        raw_aliases = aliases if aliases is not None else load_aliases()
        # An alias pointing at a symbol NSE no longer lists (renames, demergers)
        # is dropped here instead of producing a dead ticker.
        self.aliases = {a: s for a, s in raw_aliases.items() if s in self.equities}
        for a, s in raw_aliases.items():
            if s not in self.equities:
                log.warning("Alias %r -> %s ignored: symbol not in NSE equity list", a, s)
        self.threshold = threshold
        self.margin = margin
        self._by_norm: dict[str, list[str]] = {}
        for sym, name in self.equities.items():
            self._by_norm.setdefault(norm_name(name), []).append(sym)
        self._norm_names = list(self._by_norm)
        self._aliases_by_symbol: dict[str, list[str]] = {}
        for a, sym in self.aliases.items():
            self._aliases_by_symbol.setdefault(sym, []).append(a)

    def mentioned(self, text: str, name: str, match: "Match | None" = None) -> bool:
        """True when the articles name this company: as extracted, by its official
        NSE name, its symbol, or one of its aliases ("RIL" for Reliance)."""
        haystack = f" {norm_name(text)} "
        candidates = {norm_name(name)}
        if match:
            candidates.add(norm_name(match.company))
            candidates.add(norm_name(match.symbol))
            candidates.update(self._aliases_by_symbol.get(match.symbol, []))
        return any(c and f" {c} " in haystack for c in candidates)

    def resolve(self, name: str) -> Match | None:
        q = norm_name(name)
        if not q:
            return None
        if q in self.aliases:
            sym = self.aliases[q]
            return Match(sym, self.equities[sym], 100.0, "alias")
        # The model sometimes writes the bare symbol ("HDFCBANK").
        upper = name.strip().upper()
        if upper in self.equities and " " not in upper and len(upper) >= 3:
            return Match(upper, self.equities[upper], 100.0, "alias")
        syms = self._by_norm.get(q)
        if syms and len(syms) == 1:
            return Match(syms[0], self.equities[syms[0]], 100.0, "exact")
        # Short single-word names ("Tata", "Bajaj") are too ambiguous to fuzz.
        if len(q.split()) == 1 and len(q) < 6:
            return None
        hits = process.extract(q, self._norm_names, scorer=fuzz.token_sort_ratio, limit=2)
        if not hits or hits[0][1] < self.threshold:
            return None
        if len(hits) > 1 and hits[0][1] - hits[1][1] < self.margin:
            return None
        syms = self._by_norm[hits[0][0]]
        if len(syms) != 1:
            return None
        return Match(syms[0], self.equities[syms[0]], float(hits[0][1]), "fuzzy")
