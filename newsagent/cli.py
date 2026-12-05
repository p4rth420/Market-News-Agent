"""Command line: python -m newsagent <command>

  setup      create the database and download the NSE equity list
  ingest     pull RSS headlines                       (phase 1)
  cluster    merge duplicate coverage                 (phase 2)
  analyze    triage + extraction + tickers, uses API  (phases 3-4)
  brief      rank, prices, report, log, deliver       (phases 5-7)
  run        all of the above in order (the daily job)
  evaluate   forward returns vs Nifty 50              (phase 8)
  status     counts of what is stored
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import timedelta

from . import config, db


def _print(obj) -> None:
    print(json.dumps(obj, indent=2, default=str) if not isinstance(obj, str) else obj)


def cmd_setup(conn, args) -> None:
    from .tickers import Resolver, download_equity_list

    path = download_equity_list()
    r = Resolver()
    _print({"database": str(config.DB_PATH), "nse_list": str(path),
            "symbols": len(r.equities), "aliases_loaded": len(r.aliases)})


def cmd_ingest(conn, args) -> None:
    from .ingest import ingest

    _print(ingest(conn))


def cmd_cluster(conn, args) -> None:
    from .dedupe import cluster_articles

    _print(cluster_articles(conn))


def cmd_analyze(conn, args) -> None:
    from .analyze import analyze

    _print(analyze(conn, limit=args.max_clusters))


def cmd_brief(conn, args) -> None:
    from .brief import build_brief

    _print(build_brief(conn, send=not args.no_send))


def cmd_run(conn, args) -> None:
    for name, fn in (("ingest", cmd_ingest), ("cluster", cmd_cluster), ("analyze", cmd_analyze), ("brief", cmd_brief)):
        print(f"== {name}")
        fn(conn, args)


def cmd_evaluate(conn, args) -> None:
    from . import evaluate

    _print(evaluate.update_outcomes(conn))
    df = evaluate.outcomes_frame(conn)
    print()
    print(evaluate.summarize(df))
    if args.csv:
        print(f"\nExported {len(df)} rows to {evaluate.export_csv(df, args.csv)}")


def cmd_status(conn, args) -> None:
    since = db.iso(db.utcnow() - timedelta(hours=config.LOOKBACK_HOURS))
    q = lambda sql, *p: conn.execute(sql, p).fetchone()[0]  # noqa: E731
    _print({
        "articles_total": q("SELECT COUNT(*) FROM articles"),
        f"articles_last_{config.LOOKBACK_HOURS}h": q("SELECT COUNT(*) FROM articles WHERE published_at >= ?", since),
        "clusters_in_window": q("SELECT COUNT(*) FROM clusters WHERE first_seen >= ?", since),
        "relevant_in_window": q("SELECT COUNT(*) FROM clusters WHERE first_seen >= ? AND triage='relevant'", since),
        "events_total": q("SELECT COUNT(*) FROM events"),
        "ideas_logged": q("SELECT COUNT(*) FROM ideas"),
        "briefs": q("SELECT COUNT(DISTINCT brief_date) FROM ideas"),
        "outcomes": q("SELECT COUNT(*) FROM outcomes"),
    })


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")  # Windows consoles default to cp1252
        except AttributeError:
            pass
    p = argparse.ArgumentParser(prog="newsagent", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("setup")
    sub.add_parser("ingest")
    sub.add_parser("cluster")
    a = sub.add_parser("analyze")
    a.add_argument("--max-clusters", type=int, default=None, help="cap on stories sent to the model")
    b = sub.add_parser("brief")
    b.add_argument("--no-send", action="store_true", help="write the report files but do not deliver")
    r = sub.add_parser("run")
    r.add_argument("--max-clusters", type=int, default=None)
    r.add_argument("--no-send", action="store_true")
    e = sub.add_parser("evaluate")
    e.add_argument("--csv", type=lambda s: __import__("pathlib").Path(s), default=None,
                   help="also export all outcomes to this CSV (e.g. for your backtester)")
    sub.add_parser("status")
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("yfinance").setLevel(logging.CRITICAL)
    logging.getLogger("httpx").setLevel(logging.WARNING)

    import anthropic

    from . import llm

    conn = db.connect()
    try:
        globals()[f"cmd_{args.command}"](conn, args)
    except TypeError as exc:
        if "authentication" not in str(exc):
            raise
        print("\nNo Claude API credentials found. Set ANTHROPIC_API_KEY in .env, "
              "or sign in once with `ant auth login`.", file=sys.stderr)
        return 2
    except anthropic.AuthenticationError:
        print("\nThe Claude API rejected the key. Check ANTHROPIC_API_KEY in .env.", file=sys.stderr)
        return 2
    except anthropic.PermissionDeniedError as exc:
        print(f"\nThe API key lacks access: {exc.message}", file=sys.stderr)
        return 2
    except (anthropic.BadRequestError, anthropic.NotFoundError) as exc:
        print(f"\nThe Claude API refused the request: {exc.message}\n"
              "Check NEWSAGENT_*_MODEL settings in .env.", file=sys.stderr)
        return 2
    except llm.OllamaUnavailable as exc:
        print(f"\n{exc}", file=sys.stderr)
        return 2
    except FileNotFoundError as exc:
        print(f"\n{exc}", file=sys.stderr)
        return 2
    finally:
        conn.close()
    return 0
