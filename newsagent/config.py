"""Central configuration: feeds, models, thresholds, paths.

Values that differ per machine (keys, delivery targets) come from environment
variables, loaded from a .env file in the project root if present.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

DATA_DIR = Path(os.getenv("NEWSAGENT_DATA_DIR", ROOT / "data"))
DB_PATH = Path(os.getenv("NEWSAGENT_DB", DATA_DIR / "agent.db"))
NSE_LIST_PATH = DATA_DIR / "EQUITY_L.csv"
ALIASES_PATH = DATA_DIR / "aliases.csv"
REPORTS_DIR = Path(os.getenv("NEWSAGENT_REPORTS_DIR", ROOT / "reports"))

IST = ZoneInfo("Asia/Kolkata")
NSE_EQUITY_LIST_URL = "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv"

# A browser-like User-Agent: several Indian news sites and NSE reject the default
# python-requests agent.
HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept": "application/rss+xml, application/xml, text/xml, text/csv, */*",
}


@dataclass(frozen=True)
class Feed:
    key: str
    outlet: str  # used to count independent sources
    url: str
    enabled: bool = True


FEEDS: list[Feed] = [
    Feed("et_markets", "Economic Times", "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms"),
    Feed("et_stocks", "Economic Times", "https://economictimes.indiatimes.com/markets/stocks/rssfeeds/2146842.cms"),
    Feed("et_economy", "Economic Times", "https://economictimes.indiatimes.com/news/economy/rssfeeds/1373380680.cms"),
    Feed("et_companies", "Economic Times", "https://economictimes.indiatimes.com/news/company/corporate-trends/rssfeeds/2143429.cms"),
    Feed("mint_markets", "Mint", "https://www.livemint.com/rss/markets"),
    Feed("mint_companies", "Mint", "https://www.livemint.com/rss/companies"),
    Feed("mint_economy", "Mint", "https://www.livemint.com/rss/economy"),
    Feed("bs_markets", "Business Standard", "https://www.business-standard.com/rss/markets-106.rss"),
    Feed("bs_companies", "Business Standard", "https://www.business-standard.com/rss/companies-101.rss"),
    Feed("bs_economy", "Business Standard", "https://www.business-standard.com/rss/economy-102.rss"),
    # Moneycontrol's public RSS feeds stopped updating in April 2024 (checked
    # 2026-12-05). Kept here, disabled, so they are easy to re-enable if revived.
    Feed("mc_business", "Moneycontrol", "https://www.moneycontrol.com/rss/business.xml", enabled=False),
    Feed("mc_latest", "Moneycontrol", "https://www.moneycontrol.com/rss/latestnews.xml", enabled=False),
]

# ---- Pipeline windows and thresholds --------------------------------------
LOOKBACK_HOURS = int(os.getenv("NEWSAGENT_LOOKBACK_HOURS", "48"))
STALE_FEED_DAYS = 7  # warn when a feed's newest item is older than this

DEDUPE_TITLE_THRESHOLD = 72  # fuzzy title score, applied after the name/direction guards in dedupe.py
TICKER_MATCH_THRESHOLD = 90  # rapidfuzz token_sort_ratio on normalised names
TICKER_MATCH_MARGIN = 4  # best match must beat the runner-up by this much

TOP_STOCK_IDEAS = int(os.getenv("NEWSAGENT_TOP_STOCKS", "10"))
TOP_SECTOR_IDEAS = int(os.getenv("NEWSAGENT_TOP_SECTORS", "5"))
PRICED_IN_PCT = 3.0  # flag an idea whose stock already moved this much its way

# ---- Models ---------------------------------------------------------------
# Which backend runs triage and extraction:
#   ollama    - a local model through Ollama: free, no API key, slower and less accurate
#   anthropic - the Claude API: needs ANTHROPIC_API_KEY (or `ant auth login`)
#   auto      - anthropic when ANTHROPIC_API_KEY is set, otherwise ollama
_backend = os.getenv("NEWSAGENT_LLM_BACKEND", "auto").strip().lower()
LLM_BACKEND = ("anthropic" if os.getenv("ANTHROPIC_API_KEY") else "ollama") if _backend == "auto" else _backend

# Claude: triage is a yes/no relevance check on many headlines, so the small,
# cheap model; extraction needs judgement about causality and materiality.
TRIAGE_MODEL = os.getenv("NEWSAGENT_TRIAGE_MODEL", "claude-haiku-5-5")
EXTRACT_MODEL = os.getenv("NEWSAGENT_EXTRACT_MODEL", "claude-opus-5-5")
EXTRACT_EFFORT = os.getenv("NEWSAGENT_EXTRACT_EFFORT", "medium")

# Ollama: one local model for both steps. Reasoning ("thinking") is off by
# default: on qwen3.5:4b it made a 4-story extraction batch take 90-110 s instead
# of 11 s, wrote 4-5k tokens that overflowed an 8k context, and did not visibly
# improve the answers (tested 2026-12-05). If you turn it on, raise NUM_CTX to 16384.
OLLAMA_HOST = os.getenv("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
if not OLLAMA_HOST.startswith("http"):
    OLLAMA_HOST = "http://" + OLLAMA_HOST
OLLAMA_MODEL = os.getenv("NEWSAGENT_OLLAMA_MODEL", "qwen3.5:4b")
OLLAMA_THINK_TRIAGE = os.getenv("NEWSAGENT_OLLAMA_THINK_TRIAGE", "false").lower() == "true"
OLLAMA_THINK_EXTRACT = os.getenv("NEWSAGENT_OLLAMA_THINK_EXTRACT", "false").lower() == "true"
_default_ctx = "16384" if (OLLAMA_THINK_TRIAGE or OLLAMA_THINK_EXTRACT) else "8192"
OLLAMA_NUM_CTX = int(os.getenv("NEWSAGENT_OLLAMA_NUM_CTX", _default_ctx))  # Ollama's default 4096 is too small
OLLAMA_TIMEOUT = int(os.getenv("NEWSAGENT_OLLAMA_TIMEOUT", "600"))  # seconds per call

# Stories per model call. A small local model does better on short batches.
TRIAGE_BATCH = 40 if LLM_BACKEND == "anthropic" else 20
EXTRACT_BATCH = 8 if LLM_BACKEND == "anthropic" else 4
# Cost guards. Triage on the small model is cheap, so it gets a much higher cap
# than extraction on the strong model.
MAX_TRIAGE_PER_RUN = int(os.getenv("NEWSAGENT_MAX_TRIAGE", "800"))
MAX_CLUSTERS_PER_RUN = int(os.getenv("NEWSAGENT_MAX_CLUSTERS", "150"))  # extraction

# ---- Evaluation -----------------------------------------------------------
BENCHMARK_SYMBOL = "^NSEI"  # Nifty 50 on Yahoo Finance
HORIZONS = (1, 5, 20)  # trading days

# ---- Delivery (all optional) ----------------------------------------------
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
SMTP_HOST = os.getenv("SMTP_HOST", "")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER", "")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
EMAIL_FROM = os.getenv("EMAIL_FROM") or SMTP_USER  # a blank EMAIL_FROM= line in .env also falls back
EMAIL_TO = os.getenv("EMAIL_TO", "")
