# News-Driven Trade Ideas Agent (Indian Markets)

Reads the last 48 hours of Indian business headlines, works out which listed companies and sectors they affect, and produces a ranked morning brief of bullish and bearish ideas. Each idea comes with a one-line reason, the price move since the news, and links to every source. Every idea is logged with its time and price, so forward returns can be measured against the Nifty 50.

For the libraries and services it is built on, see [docs/TECHNOLOGIES.md](docs/TECHNOLOGIES.md).

It is an idea generator, not a trading system. Public news is usually priced in within minutes, and the model has no view of valuation, so read the sources before acting on anything. **Not investment advice.**

## Quick start

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
copy .env.example .env
.venv\Scripts\python -m newsagent setup
.venv\Scripts\python -m newsagent -v run --no-send
```

The two model steps run on either of two backends, set by `NEWSAGENT_LLM_BACKEND` in `.env`:

| Backend | Needs | Cost | Speed | Quality |
| --- | --- | --- | --- | --- |
| `ollama` (default when no API key is set) | [Ollama](https://ollama.com) running, plus a model: `ollama pull qwen3.5:4b` | Free | Minutes per run on a laptop GPU | Lower: small local model |
| `anthropic` | `ANTHROPIC_API_KEY` in `.env`, or `ant auth login` | Pay per use | Faster | Higher |

The default local model, `qwen3.5:4b` (3.3 GB), fits a 6 GB laptop GPU. With more video memory, a larger model (set `NEWSAGENT_OLLAMA_MODEL`) should extract better.

The brief is written to `reports/brief-YYYY-MM-DD.md` and `.html`. Fill in the Telegram or SMTP settings in `.env` and drop `--no-send` to have it delivered.

On Windows, if `pip` fails with "No such file or directory" under `site-packages\anthropic\...`, your Python is hitting the 260-character path limit. Create the virtual environment in a short folder (for example `C:\venvs\newsagent`), or enable long paths in Windows.

## Commands

| Command | Phase | What it does | Uses the model |
| --- | --- | --- | --- |
| `setup` | 0 | Creates `data/agent.db`, downloads NSE's `EQUITY_L.csv` (about 2,600 symbols) | No |
| `ingest` | 1 | Pulls headlines from 10 RSS feeds (ET, Mint, Business Standard); no scraping | No |
| `cluster` | 2 | Merges duplicate coverage of one story across outlets | No |
| `analyze` | 3–4 | Relevance triage, then structured extraction (local Ollama model, or Claude Haiku 5.5 / Opus 5.5); maps names to NSE symbols | Yes |
| `brief` | 5–7 | Ranks ideas, adds price context, writes and delivers the brief, logs every idea | No |
| `run` | 1–7 | `ingest`, `cluster`, `analyze`, `brief` in order: one full run | Yes |
| `evaluate` | 8 | Forward returns at 1, 5 and 20 trading days vs the Nifty 50, with slices; `--csv` exports for your backtester | No |
| `status` | | Counts of stored articles, stories, events, ideas and outcomes | No |

Add `-v` before the command for progress logs, e.g. `python -m newsagent -v run`.

## How it works

1. **Ingest.** RSS only, from the feeds in `newsagent/config.py`. Duplicate URLs are dropped on insert. Auto-generated quote pages ("X Share Price Highlights") are skipped. A feed whose newest item is over 7 days old is flagged as stale in the brief.
2. **Cluster.** Headlines of the same story are grouped so that four outlets count as four sources of one event. Fuzzy text alone would merge "HDFC Bank Q2 profit rises 11%" with the ICICI Bank headline of the same shape, so the names in both headlines must overlap first, and headlines moving in opposite directions never merge.
3. **Triage.** The model marks each story as market-relevant or not (Claude Haiku 5.5, 40 per call; or the local model, 20 per call).
4. **Extract.** The model returns JSON constrained to a schema (Claude Opus 5.5, 8 stories per call; or the local model, 4 per call; its reasoning mode is off by default because on `qwen3.5:4b` it was 10x slower with no clear gain). Each story gets companies (names only, never tickers), sectors (a fixed list of 21), event type, direction, materiality 1–5, confidence and a one-line causal reason. On Claude, if the model declines a batch on policy grounds, the server-side fallback re-runs it on another model in the same call. On Ollama, a batch that times out or overflows the context is skipped and retried on the next run; if Ollama is not running, the run stops with a hint.
5. **Resolve tickers.** Each name is looked up in `data/aliases.csv` (about 210 short names and brands), then the official NSE name, then a fuzzy match that must be strong (≥ 90) and clear of the runner-up by 4 points. Anything else is dropped and counted in the brief's run notes, never guessed. Aliases pointing at a symbol NSE no longer lists are ignored with a warning.
6. **Rank.** For each stock and sector: sum of direction × materiality × confidence weight (low 0.6, medium 1, high 1.3). Only the strongest story per event type and direction counts, so one story worded two ways is not double-counted. The total is scaled by +25% per extra independent outlet. Conflicting stories lower the net and the stated confidence. The top 10 stocks and top 5 sectors make the brief.
7. **Price context.** Daily bars from Yahoo Finance (`SYMBOL.NS`, NSE sector indices for sectors). The move since the news is the latest price against the close of the last session that ended before the story broke. An idea is flagged "may be priced in" when it already moved 3% or more its way.
8. **Log and evaluate.** Ideas are stored before any outcome is known. Re-running a brief on the same day keeps the first-logged entry. Evaluation enters at the open of the first session after the idea was logged and exits at the close of the 1st, 5th and 20th session. Bullish ideas are scored long, bearish short. Excess return is the signed return minus the signed Nifty 50 return over the same sessions.

## Running it

The agent runs only when you start it; nothing is scheduled. The easiest way is to double-click `run.bat`: it runs everything below and shows whether the email went out. From PowerShell, the equivalent is:

```powershell
powershell -ExecutionPolicy Bypass -File .
un_daily.ps1
```

It logs to `logs
un-YYYY-MM-DD.log`. Run it before the 09:15 open for the brief to be useful that day. Ollama must be running.

**GitHub Actions** (optional): `.github/workflows/daily-brief.yml` also runs only on demand (Actions tab -> daily-brief -> Run workflow). Add `ANTHROPIC_API_KEY` and any delivery settings as repository secrets. Runners are temporary, so the workflow commits `data/agent.db` and `reports/` back after each run; use a private repository. GitHub's runners cannot reach Ollama on your PC, so this route needs the `anthropic` backend.

## Cost

With the `ollama` backend there is no API cost. The rest of this section applies to the `anthropic` backend. These figures are estimates, not measurements. A typical weekday has about 100–200 new stories. Triage on Haiku 5.5 costs well under $0.01 a day. Extraction on Opus 5.5 ($4 / $20 per million input / output tokens) is roughly $0.50–1.50 a day for 50–100 relevant stories. The first run on an empty database processes the full 48-hour window. `NEWSAGENT_MAX_CLUSTERS` (default 150) caps the stories sent to Opus per run. To cut cost further, set `NEWSAGENT_EXTRACT_EFFORT=low` or `NEWSAGENT_EXTRACT_MODEL=claude-sonnet-5-5`, then check quality on a sample first.

## Checking quality (Phase 3 gate)

The spec's gate is a hand-check of about 30 extractions at 80% or better before relying on later phases. To pull a sample:

```powershell
python -c "import sqlite3; c=sqlite3.connect('data/agent.db'); [print(r) for r in c.execute('select c.title, e.event_type, e.materiality, e.confidence, ee.name, ee.direction, ee.ticker, e.reason from events e join clusters c on c.id=e.cluster_id join event_entities ee on ee.event_id=e.id order by random() limit 30')]"
```

## Tests

```powershell
python -m pytest
```

There are 36 offline tests. They cover ingestion, clustering (including real headline pairs from 5 Dec 2026), ticker resolution, the full triage → extraction → ranking → report path with a fake Claude client, the Ollama backend against a fake HTTP server, price context, and forward returns. They make no network or API calls.

## Known limitations

- **Moneycontrol** feeds are disabled: their public RSS stopped updating in April 2024. NSE and BSE announcement feeds are not added yet, per the spec's "RSS first" note.
- **Tata Motors** has demerged. The NSE list now has TMPV (passenger vehicles, including JLR) and TMCV (listed as "Tata Motors Limited"). A headline that just says "Tata Motors" resolves to TMCV.
- **Headline clustering** is heuristic. Different wordings of one event still slip through as separate stories. Ranking compensates by counting such repeats once, and the source count uses distinct outlets.
- **Price context** uses daily bars, so the move since the news is session-level, not intraday.
- **Sectors** with no reliable index on Yahoo Finance (cement, telecom, chemicals and others; see `newsagent/sectors.py`) appear in the brief without price data and are not evaluated.
- The evaluation is self-contained. Export with `evaluate --csv` to run the same ideas through your own backtester.
