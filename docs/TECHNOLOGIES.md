# Technologies used

This page lists what the agent is built from and why each piece was chosen. For setup and commands, see the [README](../README.md).

## At a glance

| Layer | Technology | Used for |
| --- | --- | --- |
| Language | Python 3.11 | Everything |
| News input | RSS feeds, `feedparser` | Headlines and summaries from Economic Times, Mint and Business Standard |
| Duplicate detection | `rapidfuzz` | Grouping the same story from different outlets |
| Language models | Ollama with `qwen3.5:4b` (local, default) or the Claude API (`anthropic`) | Relevance triage and structured event extraction |
| Ticker lookup | NSE equity list (`EQUITY_L.csv`), `rapidfuzz` | Mapping company names to NSE symbols |
| Market data | `yfinance` (Yahoo Finance) | Prices since the news, sector indices, Nifty 50 benchmark |
| Analysis | `pandas` | Forward returns and summaries |
| Storage | SQLite (Python's built-in `sqlite3`) | Articles, stories, events, ideas, outcomes |
| Configuration | `python-dotenv` | Reading settings and secrets from `.env` |
| HTTP | `requests` | Feeds, NSE list, Ollama, Telegram |
| Delivery | SMTP (`smtplib`, built in), Telegram Bot API | Emailing or messaging the brief |
| Testing | `pytest` | 39 offline tests with fake model clients |
| Running it | PowerShell and batch scripts (`run_daily.ps1`, `run.bat`); optional GitHub Actions workflow | One-command manual runs |

## Pipeline

```
RSS feeds ──> ingest ──> dedupe ──> triage (model) ──> extract (model) ──> ticker lookup
                                                                              │
     outcomes <── evaluate <── idea log <── brief (email / Telegram) <── rank + prices
```

Each step stores its results in SQLite, so a run picks up where the last one stopped and a story is never sent to the model twice.

## Components

### News ingestion: RSS and `feedparser`
Ten public RSS feeds (markets, companies and economy sections of three outlets) are read with `feedparser`. URLs are normalised, HTML is stripped from summaries, and templated pages (daily "stocks to watch" lists and the like) are filtered out. RSS was chosen over scraping because it is stable, light and does not touch paywalled content. Moneycontrol's feeds are configured but disabled because they stopped updating in April 2024.

### Duplicate detection: `rapidfuzz`
The same story usually appears in several outlets with different headlines. Headlines are compared with `rapidfuzz` fuzzy matching (`token_sort_ratio`, and `token_set_ratio` when the titles are long enough), with two guards that stop false merges: the proper nouns in both headlines must overlap (so "HDFC Bank results" and "ICICI Bank results" stay apart), and headlines with opposite verbs ("rises" vs "falls") are never merged. The number of independent outlets per story feeds into the ranking.

### Language models
Two model steps, both returning JSON that is forced to match a schema:

1. **Triage**: a yes/no check on every story: could this plausibly move an Indian-listed stock or sector?
2. **Extraction**: for relevant stories, a structured event: one-line reason, event type, companies and sectors with a direction (bullish, bearish, mixed), materiality from 1 to 5 and confidence.

Two interchangeable backends:

- **Ollama (default)**: runs `qwen3.5:4b` locally through Ollama's HTTP API (`/api/chat`) with a JSON schema in the `format` field and temperature 0. Free and private; fits a 6 GB laptop GPU. The model's "thinking" mode is switched off because it was 8 to 10 times slower and overflowed the context window without better answers.
- **Claude API**: `claude-haiku-5-5` for triage (cheap, fast) and `claude-opus-5-5` for extraction, through the official `anthropic` Python SDK, using structured outputs (`output_config.format`) for schema-valid JSON. Chosen automatically when `ANTHROPIC_API_KEY` is set.

Guards around the models:
- The model never supplies ticker symbols; names are looked up in NSE's own list.
- A company the articles never name is dropped, which catches invented or swapped companies.
- Failed batches are skipped and retried on the next run; a bad API key or rate limit stops the run cleanly.

**Measured accuracy** (hand-checked, local model, December 2026): 30 of 40 extractions correct (75%). Most errors are sector tags inferred from thin evidence. See "Checking quality" in the README.

### Ticker lookup: NSE equity list
Company names are matched to NSE symbols in three steps: a hand-kept alias table (`data/aliases.csv`, for names like "SBI", "L&T", "Airtel"), an exact match on the normalised official name, then a fuzzy match accepted only when it is strong and clearly ahead of the runner-up. Anything else is dropped rather than guessed. The list is downloaded from NSE by `python -m newsagent setup`.

### Market data: `yfinance`
Daily price bars from Yahoo Finance: `SYMBOL.NS` for stocks, NSE sector indices for sectors, `^NSEI` (Nifty 50) as the benchmark. Used for the "price since news" line in the brief (with a flag when a stock has already moved 3% its way) and for evaluation.

### Ranking
Each idea gets a score from its direction, materiality and confidence, boosted by the number of independent outlets. When stories conflict (one bullish, one bearish), the confidence is lowered. The top stock and sector ideas make the brief.

### Storage: SQLite
A single file, `data/agent.db`, with tables for articles, story clusters, events, event entities, logged ideas, outcomes and feed fetch logs. SQLite needs no server and is part of Python.

### Evaluation: `pandas`
Every idea is logged with its time and price before any outcome is known. Returns are measured from the open of the first trading session after the idea was logged to the close of the 1st, 5th and 20th sessions, scored long for bullish ideas and short for bearish ones, and compared with the Nifty 50 over the same sessions. `python -m newsagent evaluate` prints the summary and can export a CSV.

### Delivery: SMTP and Telegram
The brief is written as Markdown and HTML. If configured in `.env`, it is emailed over SMTP with STARTTLS (for Gmail, with an app password) and/or sent through a Telegram bot, split into messages under Telegram's length limit. Each channel is skipped when not configured.

### Configuration: `.env` and `python-dotenv`
Keys, passwords and delivery addresses live in a local `.env` file that is never committed. `.env.example` is the blank template. Thresholds, feeds and model names are in `newsagent/config.py`, and most can be overridden with `NEWSAGENT_*` environment variables.

### Testing: `pytest`
39 tests run offline in a few seconds. Fake clients stand in for both the Claude API and Ollama, so the tests cover parsing, duplicate detection, ticker lookup, the company-name guard, ranking, evaluation maths and the command line without network access.

### Running it
The agent runs only when started by hand: double-click `run.bat`, or run `run_daily.ps1` from PowerShell. Both run the full pipeline, send the brief and update outcomes, with logs in `logs/`. The GitHub Actions workflow in `.github/workflows/` can also be started by hand (Claude backend only, since GitHub's servers cannot reach Ollama on your PC).

## Project layout

```
newsagent/
  config.py     settings, feeds, model names, thresholds
  db.py         SQLite schema and helpers
  ingest.py     RSS fetching and cleaning
  dedupe.py     grouping duplicate stories
  llm.py        prompts, JSON schemas, Ollama and Claude backends
  analyze.py    triage and extraction runs, storing events
  tickers.py    NSE list, aliases and name matching
  sectors.py    sector list, descriptions and index symbols
  prices.py     Yahoo Finance prices and trading sessions
  rank.py       scoring and choosing ideas
  report.py     Markdown, HTML and Telegram formatting
  deliver.py    email and Telegram sending
  brief.py      building, logging and delivering the brief
  evaluate.py   forward returns against the Nifty 50
  cli.py        command line (setup, ingest, cluster, analyze, brief, run, evaluate, status)
data/aliases.csv  short names and brands mapped to NSE symbols
tests/            pytest suite
docs/             this document
```
