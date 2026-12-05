"""Offline tests: no network, no API calls. Run with `python -m pytest`."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pandas as pd
import pytest

import requests

from newsagent import analyze, brief, config, db, dedupe, evaluate, ingest, llm, prices, rank, report
from newsagent.tickers import Resolver, norm_name

EQUITIES = {
    "HDFCBANK": "HDFC Bank Limited",
    "TATASTEEL": "Tata Steel Limited",
    "TATAPOWER": "The Tata Power Company Limited",
    "INFY": "Infosys Limited",
    "SBIN": "State Bank of India",
    "ICICIBANK": "ICICI Bank Limited",
    "ICICIGI": "ICICI Lombard General Insurance Company Limited",
    "BHARTIARTL": "Bharti Airtel Limited",
    "SWIGGY": "Swiggy Limited",
    "ETERNAL": "Eternal Limited",
}
ALIASES = {norm_name("SBI"): "SBIN", norm_name("Airtel"): "BHARTIARTL", norm_name("Old Co"): "GONE"}


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()


@pytest.fixture
def resolver():
    return Resolver(EQUITIES, ALIASES)


def _hours_ago(h: float) -> str:
    return db.iso(db.utcnow() - timedelta(hours=h))


def add_article(conn, title, outlet="Mint", url=None, hours_ago=2.0, summary=""):
    url = url or f"https://example.com/{abs(hash((title, outlet)))}"
    conn.execute(
        """INSERT INTO articles (url, url_norm, feed, outlet, title, summary, published_at, fetched_at)
           VALUES (?,?,?,?,?,?,?,?)""",
        (url, ingest.normalize_url(url), "test", outlet, title, summary, _hours_ago(hours_ago), _hours_ago(0)),
    )


# ---- Phase 1 ------------------------------------------------------------------

def test_clean_text_and_url_normalisation():
    assert ingest.clean_text("<p>M&amp;M   shares rise</p>") == "M&M shares rise"
    assert ingest.clean_text("<b>Tata</b> &amp; Sons") == "Tata & Sons"
    a = ingest.normalize_url("https://Example.com/a/b/?utm_source=x#frag")
    assert a == ingest.normalize_url("https://example.com/a/b")


def test_store_entries_skips_duplicate_urls(conn):
    feed = config.Feed("t", "Mint", "https://x")
    entries = [
        {"link": "https://ex.com/story?utm=1", "title": "Infosys wins deal", "summary": "s"},
        {"link": "https://ex.com/story", "title": "Infosys wins deal (updated)", "summary": "s"},
        {"link": "", "title": "no link"},
        {"link": "https://ex.com/q", "title": "Wipro Share Price Highlights: Wipro Stock Price History"},
    ]
    assert ingest.store_entries(conn, feed, entries, db.utcnow()) == 1


# ---- Phase 2 ------------------------------------------------------------------

def test_cluster_merges_same_story_and_keeps_different_ones_apart(conn):
    add_article(conn, "Tata Steel Q2 net profit jumps 40% on lower input costs", "Mint")
    add_article(conn, "Tata Steel Q2 net profit jumps 40%, beats estimates on lower input costs", "Business Standard")
    add_article(conn, "Infosys bags $1.5 billion deal from European bank", "Economic Times")
    add_article(conn, "Sensex falls", "Mint")
    add_article(conn, "Sensex falls 600 points as IT stocks drag", "Economic Times")
    stats = dedupe.cluster_articles(conn)
    assert stats["articles"] == 5
    groups = conn.execute(
        "SELECT cluster_id, COUNT(*) n FROM articles GROUP BY cluster_id ORDER BY n DESC"
    ).fetchall()
    assert groups[0]["n"] == 2  # the two Tata Steel stories
    assert len(groups) == 4  # short "Sensex falls" is not merged on a word subset


@pytest.mark.parametrize("a,b,same", [
    ("Tata Steel Q2 net profit jumps 40% on lower coking coal costs",
     "Tata Steel Q2 net profit jumps 40%, beats street estimates", True),
    ("Infosys Q2 results: net profit rises 13% to Rs 7,364 crore",
     "Infosys Q2 profit up 13% YoY at Rs 7,364 crore, beats estimates", True),
    ("HDFC Bank Q2 results: profit rises 11%", "ICICI Bank Q2 results: profit rises 11%", False),
    ("Sensex falls 600 points as IT stocks drag", "Sensex rises 600 points as IT stocks gain", False),
    ("Tata Steel Q2 net profit jumps 40% on lower coking coal costs",
     "Tata Steel faces Rs 2,000 crore tax demand from GST authorities", False),
    # Real pairs from the 2026-12-05 feeds
    ("OECD raises India's FY27 GDP forecast by 40 bps to 7.5%, in line with RBI",
     "RBI MPC raises FY27 inflation forecast to 5.3%, projects GDP growth at 7.5%", False),
    ("Vodafone Idea gets three-month spectrum extension in four telecom circles",
     "Vodafone Idea gets 3-month extension for spectrum expiring in Dec 2026", True),
    ("Flipkart moves to transfer NBFC licence to PhonePe; duo seek RBI nod",
     "Flipkart seeks RBI nod to transfer NBFC licence to PhonePe ahead of IPO", True),
])
def test_same_story(a, b, same):
    assert dedupe.same_story(a, b, config.DEDUPE_TITLE_THRESHOLD) is same


def test_new_article_joins_cluster_from_earlier_run(conn):
    add_article(conn, "RBI cuts repo rate by 25 basis points to 5.25%", "Mint", hours_ago=5)
    dedupe.cluster_articles(conn)
    add_article(conn, "RBI cuts repo rate by 25 basis points to 5.25 per cent", "Economic Times", hours_ago=1)
    stats = dedupe.cluster_articles(conn)
    assert stats == {"articles": 1, "new_clusters": 0, "joined_existing": 1}


# ---- Phase 4 ------------------------------------------------------------------

@pytest.mark.parametrize("name,symbol,method", [
    ("SBI", "SBIN", "alias"),
    ("State Bank of India", "SBIN", "exact"),
    ("HDFC Bank Ltd.", "HDFCBANK", "exact"),
    ("Tata Power", "TATAPOWER", "exact"),
    ("Bharti Airtel", "BHARTIARTL", "exact"),
    ("Infosys", "INFY", "exact"),
    ("INFY", "INFY", "alias"),
])
def test_resolver_matches(resolver, name, symbol, method):
    m = resolver.resolve(name)
    assert m is not None and m.symbol == symbol and m.method == method


@pytest.mark.parametrize("name", ["Tata", "ICICI", "Some Unlisted Startup Pvt Ltd", "Old Co", ""])
def test_resolver_drops_ambiguous_or_unknown(resolver, name):
    assert resolver.resolve(name) is None


def test_resolver_ignores_alias_to_delisted_symbol(resolver):
    assert norm_name("Old Co") not in resolver.aliases


# ---- Phases 3-5 with a fake model ---------------------------------------------

class FakeClient:
    """Stands in for anthropic.Anthropic: returns canned structured-output JSON."""

    def __init__(self, triage_fn, extract_fn):
        self.calls = []
        outer = self

        class _Messages:
            def create(self, **kw):
                outer.calls.append(kw)
                body = kw["messages"][0]["content"]
                data = triage_fn(body) if body.startswith("Headlines:") else extract_fn(body)
                return SimpleNamespace(stop_reason="end_turn",
                                       content=[SimpleNamespace(type="thinking", thinking=""),
                                                SimpleNamespace(type="text", text=json.dumps(data))])

        self.messages = _Messages()
        self.beta = SimpleNamespace(messages=_Messages())


def _ids_in(body: str, prefix: str) -> list[int]:
    import re
    pat = r"^\[(\d+)\]" if prefix == "[" else r'cluster_id="(\d+)"'
    return [int(x) for x in re.findall(pat, body, flags=re.M)]


def _seed_stories(conn):
    add_article(conn, "Tata Steel Q2 net profit jumps 40% on lower coking coal costs", "Mint", hours_ago=10)
    add_article(conn, "Tata Steel Q2 net profit jumps 40%, beats street estimates", "Business Standard", hours_ago=9)
    add_article(conn, "Tata Steel faces Rs 2,000 crore tax demand from GST authorities", "Economic Times", hours_ago=3)
    add_article(conn, "Government imposes 12% safeguard duty on steel imports; Tata Steel, JSW to gain", "Economic Times", hours_ago=6)
    add_article(conn, "Kohli scores century in Ranchi ODI", "Mint", hours_ago=4)
    add_article(conn, "Zentrix Robotics raises seed round", "Mint", hours_ago=4)
    dedupe.cluster_articles(conn)
    return {r["title"]: r["cluster_id"] for r in conn.execute("SELECT title, cluster_id FROM articles")}


def _event(cid, *, companies=(), sectors=(), mat=3, conf="medium", etype="earnings", reason="r", relevant=True):
    return {"cluster_id": cid, "market_relevant": relevant, "event_type": etype, "materiality": mat,
            "confidence": conf, "reason": reason,
            "companies": [{"name": n, "direction": d} for n, d in companies],
            "sectors": [{"sector": s, "direction": d} for s, d in sectors]}


def test_end_to_end_with_fake_model(conn, resolver, tmp_path, monkeypatch):
    ids = _seed_stories(conn)
    profit = ids["Tata Steel Q2 net profit jumps 40% on lower coking coal costs"]
    tax = ids["Tata Steel faces Rs 2,000 crore tax demand from GST authorities"]
    duty = ids["Government imposes 12% safeguard duty on steel imports; Tata Steel, JSW to gain"]
    cricket = ids["Kohli scores century in Ranchi ODI"]
    startup = ids["Zentrix Robotics raises seed round"]

    def triage_fn(body):
        return {"decisions": [{"id": i, "relevant": i != cricket} for i in _ids_in(body, "[")]}

    canned = {
        profit: _event(profit, companies=[("Tata Steel", "bullish")], mat=4, conf="high",
                       reason="Q2 profit up 40% on cheaper coking coal, beating estimates"),
        tax: _event(tax, companies=[("Tata Steel Ltd", "bearish")], mat=2, conf="medium",
                    etype="legal_dispute", reason="Rs 2,000 crore GST demand"),
        duty: _event(duty, companies=[("Tata Steel", "bullish")], sectors=[("metals_mining", "bullish")],
                     mat=4, conf="medium", etype="regulatory_policy", reason="12% safeguard duty curbs cheap imports"),
        startup: _event(startup, companies=[("Zentrix Robotics", "bullish")], mat=1, etype="capital_raise"),
    }

    def extract_fn(body):
        return {"events": [canned[i] for i in _ids_in(body, "cluster") if i in canned]}

    client = FakeClient(triage_fn, extract_fn)
    stats = analyze.analyze(conn, backend=llm.AnthropicBackend(client), resolver=resolver)
    assert stats["triage"]["relevant"] == 4
    assert stats["extraction"]["resolved"] == 3  # the unlisted startup is dropped, not guessed
    # Extraction goes through the beta endpoint with the refusal fallback on Opus 5.5.
    extract_calls = [c for c in client.calls if c.get("betas")]
    assert extract_calls and extract_calls[0]["fallbacks"] == "default"
    assert extract_calls[0]["model"] == config.EXTRACT_MODEL

    ideas = rank.build_ideas(conn, company_names=EQUITIES)
    stocks, secs = rank.top_ideas(ideas)
    ts = stocks[0]
    assert (ts.key, ts.bias, ts.display_name) == ("TATASTEEL", "bullish", "Tata Steel Limited")
    assert ts.n_events == 2 and ts.n_conflicting == 1
    assert ts.confidence == "medium"  # high, downgraded one level for the conflicting tax story
    assert ts.n_sources == 3  # Mint + Business Standard (profit) + Economic Times (duty)
    assert ts.reason.startswith("Q2 profit up 40%") and "+1 related story" in ts.reason
    assert [s.key for s in secs] == ["metals_mining"]

    # Price context from synthetic bars: news 10h ago, so the reference close is
    # the last session that had closed by then.
    today = datetime.now(config.IST).date()
    days = [today - timedelta(days=k) for k in range(6, -1, -1)]
    bars = pd.DataFrame({"Open": [100.0] * 7, "Close": [100, 100, 100, 100, 100, 100, 106.0]}, index=days)
    prices.add_price_context([ts], history={"TATASTEEL.NS": bars})
    assert ts.entry_price == 106.0 and ts.price_at_news is not None

    meta = report.BriefMeta(datetime.now(config.IST), 4, 3, 48, ["Feed x stale"])
    md = report.to_markdown(meta, stocks, secs)
    assert "Tata Steel Limited (TATASTEEL)" in md and "not investment advice" in md
    assert "Zentrix" not in md
    tg = report.to_telegram(meta, stocks, secs)
    assert "<b>" in tg and "&" not in tg.replace("&amp;", "").replace("&lt;", "").replace("&gt;", "").replace("&quot;", "").replace("&#x27;", "")

    assert brief.log_ideas(conn, "2026-12-05", stocks + secs) == 2
    assert brief.log_ideas(conn, "2026-12-05", stocks + secs) == 0  # first-logged entry is kept


def test_same_story_worded_twice_counts_once(conn, resolver):
    add_article(conn, "Infosys wins $1.5 billion deal from European lender", "Mint")
    add_article(conn, "Infosys signs multi-year IT services contract with Nordic bank", "Economic Times")
    dedupe.cluster_articles(conn)
    cids = [r[0] for r in conn.execute("SELECT id FROM clusters")]
    assert len(cids) == 2  # headline dedupe cannot see these are one story
    for cid in cids:
        analyze.store_event(conn, _event(cid, companies=[("Infosys", "bullish")], mat=4,
                                         etype="order_win", reason=f"deal {cid}"), resolver, "test")
    (idea,) = rank.build_ideas(conn)
    assert idea.key == "INFY" and idea.n_sources == 2
    assert idea.score == pytest.approx(4 * 1.0 * 1.25)  # one story's weight, scaled for 2 outlets


def test_refusal_and_truncation_raise():
    with pytest.raises(llm.LLMError):
        llm._json_from_response(SimpleNamespace(stop_reason="refusal", stop_details=None, content=[]))
    with pytest.raises(llm.LLMError):
        llm._json_from_response(SimpleNamespace(stop_reason="max_tokens", content=[]))


# ---- Phases 6 and 8 -------------------------------------------------------------

def test_close_before_uses_last_completed_session():
    d0, d1 = date(2026, 12, 3), date(2026, 12, 4)
    df = pd.DataFrame({"Open": [10.0, 11.0], "Close": [10.5, 11.5]}, index=[d0, d1])
    at = lambda d, h, m: datetime(d.year, d.month, d.day, h, m, tzinfo=config.IST)  # noqa: E731
    assert prices.close_before(df, at(d1, 12, 0)) == 10.5  # mid-session: previous close
    assert prices.close_before(df, at(d1, 16, 0)) == 11.5  # after close
    assert prices.close_before(df, at(d0, 9, 0)) is None


def test_forward_returns_long_and_short():
    days = [date(2026, 12, d) for d in (1, 2, 3, 4, 7, 8)]
    stock = pd.DataFrame({"Open": [100, 101, 102, 103, 104, 105.0], "Close": [101, 102, 103, 104, 105, 110.0]}, index=days)
    bench = pd.DataFrame({"Open": [1000.0] * 6, "Close": [1000, 1000, 1000, 1010, 1010, 1020.0]}, index=days)
    logged = datetime(2026, 12, 1, 8, 0, tzinfo=config.IST)  # pre-market brief
    now = datetime(2026, 12, 9, 18, 0, tzinfo=config.IST)
    long_ = evaluate.forward_returns(stock, bench, logged, "bullish", horizons=(1, 5, 20), now=now)
    assert [o["horizon"] for o in long_] == [1, 5]  # 20 sessions have not happened yet
    one = long_[0]
    assert one["entry_date"] == "2026-12-01" and one["entry_price"] == 100
    assert one["ret"] == pytest.approx(0.01) and one["excess"] == pytest.approx(0.01)
    five = long_[1]
    assert five["exit_date"] == "2026-12-07"
    assert five["excess"] == pytest.approx(0.05 - 0.01)
    short = evaluate.forward_returns(stock, bench, logged, "bearish", horizons=(5,), now=now)
    assert short[0]["signed_ret"] == pytest.approx(-0.05) and short[0]["excess"] == pytest.approx(-0.04)


def test_forward_returns_enter_next_session_when_logged_intraday():
    days = [date(2026, 12, 1), date(2026, 12, 2)]
    stock = pd.DataFrame({"Open": [100.0, 200.0], "Close": [100.0, 210.0]}, index=days)
    bench = pd.DataFrame({"Open": [1.0, 1.0], "Close": [1.0, 1.0]}, index=days)
    logged = datetime(2026, 12, 1, 11, 0, tzinfo=config.IST)  # after the 1 Dec open
    out = evaluate.forward_returns(stock, bench, logged, "bullish", horizons=(1,),
                                   now=datetime(2026, 12, 3, tzinfo=config.IST))
    assert out[0]["entry_date"] == "2026-12-02" and out[0]["ret"] == pytest.approx(0.05)


# ---- Ollama backend (fake HTTP, no server needed) --------------------------------

class FakeHTTP:
    """Stands in for requests.Session: replays scripted responses, records bodies."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.bodies = []

    def post(self, url, json=None, timeout=None):
        self.bodies.append(json)
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        status, payload = r
        return SimpleNamespace(status_code=status, ok=status < 400,
                               text=payload if isinstance(payload, str) else "",
                               json=lambda: payload)


def _ollama_reply(obj, done_reason="stop"):
    return 200, {"message": {"content": json.dumps(obj)}, "done_reason": done_reason}


def test_ollama_triage_and_extract_requests(monkeypatch):
    monkeypatch.setattr(config, "OLLAMA_THINK_EXTRACT", True)
    http = FakeHTTP(
        _ollama_reply({"decisions": [{"id": 1, "relevant": False}, {"id": 99, "relevant": True}]}),
        _ollama_reply({"events": [_event(7, companies=[("Infosys", "bullish")]), _event(7), _event(8)]}),
    )
    backend = llm.OllamaBackend(host="http://ollama.test", model="m", session=http)
    out = llm.triage(backend, [{"id": 1, "title": "a"}, {"id": 2, "title": "b"}])
    assert out == {1: False, 2: True}  # unknown id ignored, missing id defaults to relevant
    events = llm.extract(backend, [{"id": 7, "articles": [{"outlet": "Mint", "title": "t"}]}])
    assert [e["cluster_id"] for e in events] == [7]  # duplicates and foreign ids dropped
    tri, ext = http.bodies
    # think is always sent explicitly: qwen3.5 reasons by default when it is absent
    assert tri["model"] == "m" and tri["format"]["required"] == ["decisions"] and tri["think"] is False
    assert tri["options"]["num_ctx"] == config.OLLAMA_NUM_CTX and tri["options"]["temperature"] == 0
    assert ext["think"] is True and ext["messages"][0]["role"] == "system"
    assert backend.model_for("extract") == "ollama/m"


def test_ollama_unavailable_and_missing_model_stop_the_run():
    down = llm.OllamaBackend(session=FakeHTTP(requests.ConnectionError("refused")))
    with pytest.raises(llm.OllamaUnavailable, match="Start the Ollama app"):
        down.json("triage", "s", "u", {})
    missing = llm.OllamaBackend(model="nope", session=FakeHTTP((404, "model not found")))
    with pytest.raises(llm.OllamaUnavailable, match="ollama pull nope"):
        missing.json("triage", "s", "u", {})


def test_ollama_context_overflow_skips_batch_and_no_think_retry(monkeypatch):
    monkeypatch.setattr(config, "OLLAMA_THINK_EXTRACT", True)
    full = llm.OllamaBackend(session=FakeHTTP(_ollama_reply({"events": []}, done_reason="length")))
    with pytest.raises(llm.LLMError, match="context limit"):
        full.json("extract", "s", "u", {})
    http = FakeHTTP((400, '{"error":"model does not support thinking"}'), _ollama_reply({"events": []}))
    plain = llm.OllamaBackend(session=http)
    assert plain.json("extract", "s", "u", {}) == {"events": []}
    assert "think" in http.bodies[0] and "think" not in http.bodies[1]


def test_analyze_skips_failed_batches_but_keeps_going(conn, resolver):
    for t in ("Infosys wins large deal", "Tata Steel cuts prices"):
        add_article(conn, t)
    dedupe.cluster_articles(conn)
    http = FakeHTTP(requests.Timeout())  # the one triage batch times out
    stats = analyze.analyze(conn, backend=llm.OllamaBackend(session=http), resolver=resolver)
    assert stats["triage"]["failed_batches"] == 1 and stats["extraction"]["clusters"] == 0


def test_cli_status_runs(tmp_path, monkeypatch, capsys):
    from newsagent import cli
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    assert cli.main(["status"]) == 0
    assert '"articles_total": 0' in capsys.readouterr().out


# ---- Company must be named in the articles ---------------------------------------

def test_companies_not_named_in_articles_are_dropped(conn, resolver):
    add_article(conn, "Swiggy share price hits record low, down 10% in two days",
                summary="SBI Securities cut its target after weak Q2 results.")
    dedupe.cluster_articles(conn)
    (cid,) = [r[0] for r in conn.execute("SELECT id FROM clusters")]
    stats = analyze.store_event(conn, _event(cid, companies=[
        ("Zomato", "bearish"),               # a similar company swapped in: dropped
        ("Swiggy Ltd", "bearish"),           # named: kept
        ("State Bank of India", "bullish"),  # named only as "SBI", an alias of SBIN: kept
        ("HDFC Bank", "bullish"),            # invented: dropped
    ]), resolver, "test")
    assert stats["not_in_source"] == 2
    kept = {r[0] for r in conn.execute("SELECT ticker FROM event_entities")}
    assert kept == {"SWIGGY", "SBIN"}


def test_reextraction_as_irrelevant_removes_old_event(conn, resolver):
    add_article(conn, "Infosys wins $1.5 billion deal from European lender")
    dedupe.cluster_articles(conn)
    (cid,) = [r[0] for r in conn.execute("SELECT id FROM clusters")]
    analyze.store_event(conn, _event(cid, companies=[("Infosys", "bullish")]), resolver, "test")
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 1
    analyze.store_event(conn, _event(cid, relevant=False), resolver, "test")
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM event_entities").fetchone()[0] == 0


def test_extraction_schema_puts_reason_before_scores():
    props = list(llm._extract_schema()["properties"]["events"]["items"]["properties"])
    assert props.index("reason") < props.index("materiality") < props.index("confidence")
    assert "metals_mining: steel" in llm.EXTRACT_SYSTEM and "not gold" in llm.EXTRACT_SYSTEM
