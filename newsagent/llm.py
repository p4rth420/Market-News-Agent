"""Phase 3: the only two model calls in the pipeline.

* triage   - yes/no per headline: could this move an Indian stock or sector?
* extract  - structured JSON per news event: companies (names only, never
             tickers), sectors, event type, direction, materiality, reason.

Two interchangeable backends run them (config.LLM_BACKEND):
* AnthropicBackend - Claude API; Haiku 5.5 for triage, Opus 5.5 for extraction
* OllamaBackend    - a local model through Ollama; free, no key, less accurate

Both constrain the reply to a JSON schema (structured outputs), and both check
for refusal / truncation before parsing.
"""
from __future__ import annotations

import json
import logging
from typing import Any

import anthropic
import requests

from . import config
from .sectors import SECTOR_KEYS, SECTOR_NOTES

log = logging.getLogger(__name__)

EVENT_TYPES = [
    "earnings", "guidance", "order_win", "merger_acquisition", "capital_raise",
    "management_change", "regulatory_policy", "legal_dispute", "broker_rating",
    "credit_rating", "dividend_buyback", "macro_data", "commodity_price",
    "product_launch", "operational", "other",
]
DIRECTIONS = ["bullish", "bearish", "mixed"]
CONFIDENCE = ["low", "medium", "high"]

TRIAGE_SYSTEM = """You screen Indian business news headlines for an equity research pipeline.

Mark an item relevant when it could plausibly move the share price of a company listed in India, or an Indian sector, over the coming days or weeks. Relevant examples: company results or guidance, order wins, deals, fund raising, management changes, regulatory or court actions, broker or credit rating changes, RBI or government policy, budget and tax changes, tariffs, commodity prices, Indian macro data.

Mark it not relevant when it is sports, entertainment, lifestyle, personal finance tips, a market wrap-up that only describes index levels, foreign news with no Indian listed-company angle, or a list of stock tips with no new information.

Return a decision for every id you are given."""

_SECTOR_LINES = "\n".join(f"  {k}: {SECTOR_NOTES[k]}" for k in SECTOR_KEYS)

EXTRACT_SYSTEM = f"""You turn Indian business news into structured events for an equity idea generator. Each event is one story, possibly covered by several outlets; you see only headlines and short summaries.

Fill the fields in this order for each event.

reason: one causal line, at most 25 words, naming the specific new fact (number, decision, counterparty) in the text. Write it first; base every later field on it.

market_relevant: true whenever the text gives a new fact about an Indian-listed company or a sector. When in doubt, true. These are all relevant: an order, a capacity expansion or new plant, a licence or spectrum extension, a fundraise, a rating change, a broker initiating or changing coverage of one named stock, a regulator's or the government's rule for a sector (even when no company is named: then fill sectors only), a commodity supply forecast that affects producers.
market_relevant is false only for these, and then leave companies and sectors empty:
- about a company whose shares do not trade in India yet: an IPO still to open or list, a private firm such as Flipkart or OYO's parent, a foreign company. A company that has already listed, even recently ("up 25% from its IPO price"), is listed.
- a report of share prices that already moved ("hits record low", "bank stocks steer gains") that gives no cause. When it gives a cause (results, a supply forecast, a rate hike), the story is relevant: the cause is the event.
- a list of stock picks, dividend or record-date calendars, or "stocks to watch" with no new information
- an analyst's or columnist's general opinion or forecast for the whole market

event_type: the kind of fact in the reason. "earnings" only when results are reported; a capacity expansion is "operational", a coverage initiation "broker_rating".

companies: only Indian-listed companies the text names. Use the name exactly as the article writes it ("Tata Steel", "HDFC Bank", "IREDA"). Never add a company the text does not name, never swap in a similar company (a Swiggy story is about Swiggy, not Zomato), never expand an abbreviation into a guessed full name, and never use a bare group name ("Tata", "Adani"). If the text names no listed company, leave the list empty.

sectors: only when the news itself is sector-wide (policy, regulation, a commodity price, macro data) or clearly hits a named group of peers. Use the sector whose description fits; leave the list empty when none fits closely. Market-wide news (a Nifty forecast, FII flows in general) gets no sector.
{_SECTOR_LINES}

direction, per company or sector: the likely effect on its share price. bullish or bearish only when the text makes the direction clear; mixed when it is two-sided or unclear. One company's trouble often helps its rivals: a failing airline is not bearish for airlines, so leave the sector out or mark it mixed. A share sale (QIP, rights issue, OFS) dilutes holders: mixed or bearish for that company unless the text gives a reason the money will clearly add value.

materiality, 1 to 5. Most stories are 2 or 3; use 4 or 5 rarely.
  1: routine or noise. Examples: an appointment below CEO level, a small product launch.
  2: minor. Examples: a broker initiating coverage, a small order, a consultation paper.
  3: notable, could move the stock 1-3%. Examples: an order worth a few percent of annual revenue, results slightly above or below estimates, a regulator's rule with modest effect.
  4: significant, 3-7%. Examples: a large acquisition, results far off estimates, a licence won or lost, a big tax demand.
  5: major, above 7%, or a policy that moves a whole sector. Examples: an RBI rate change for banks, a ban on a main product, insolvency.

confidence: how sure you are of the direction from this text alone. Default to medium. Use high only when the text states a concrete fact whose effect is unambiguous. Use low when the summary is thin or the effect depends on details not given.

Work only from the text. You have no view of current prices or valuation, so do not claim a stock is cheap, expensive or already up."""


def _triage_schema() -> dict:
    return {
        "type": "object",
        "properties": {
            "decisions": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"id": {"type": "integer"}, "relevant": {"type": "boolean"}},
                    "required": ["id", "relevant"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["decisions"],
        "additionalProperties": False,
    }


def _extract_schema() -> dict:
    entity_dir = {"type": "string", "enum": DIRECTIONS}
    return {
        "type": "object",
        "properties": {
            "events": {
                "type": "array",
                "items": {
                    "type": "object",
                    # Property order is generation order for constrained decoding:
                    # the reason comes first so the scores are based on it.
                    "properties": {
                        "cluster_id": {"type": "integer"},
                        "reason": {"type": "string"},
                        "market_relevant": {"type": "boolean"},
                        "event_type": {"type": "string", "enum": EVENT_TYPES},
                        "companies": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {"name": {"type": "string"}, "direction": entity_dir},
                                "required": ["name", "direction"],
                                "additionalProperties": False,
                            },
                        },
                        "sectors": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "sector": {"type": "string", "enum": SECTOR_KEYS},
                                    "direction": entity_dir,
                                },
                                "required": ["sector", "direction"],
                                "additionalProperties": False,
                            },
                        },
                        "materiality": {"type": "integer", "enum": [1, 2, 3, 4, 5]},
                        "confidence": {"type": "string", "enum": CONFIDENCE},
                    },
                    "required": [
                        "cluster_id", "reason", "market_relevant", "event_type",
                        "companies", "sectors", "materiality", "confidence",
                    ],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["events"],
        "additionalProperties": False,
    }


class LLMError(RuntimeError):
    pass


def _json_from_response(resp: Any) -> dict:
    """Return the parsed JSON body, or raise LLMError on refusal / truncation."""
    if resp.stop_reason == "refusal":
        details = getattr(resp, "stop_details", None)
        raise LLMError(f"model declined the request ({getattr(details, 'category', None)})")
    if resp.stop_reason == "max_tokens":
        raise LLMError("response hit max_tokens before the JSON was complete")
    text = next((b.text for b in resp.content if b.type == "text"), None)
    if text is None:
        raise LLMError(f"no text block in response (stop_reason={resp.stop_reason})")
    return json.loads(text)


# ---- Backends -------------------------------------------------------------------

class AnthropicBackend:
    """Claude API. Credentials: ANTHROPIC_API_KEY or an `ant auth login` profile."""

    name = "anthropic"
    # Models that accept the server-side refusal fallback parameter.
    _FALLBACK_MODELS = {
        "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5",
        "claude-fable-5-2", "claude-fable-5-1",
    }

    def __init__(self, client: anthropic.Anthropic | None = None):
        self.client = client or anthropic.Anthropic()

    def model_for(self, role: str) -> str:
        return config.TRIAGE_MODEL if role == "triage" else config.EXTRACT_MODEL

    def json(self, role: str, system: str, user: str, schema: dict) -> dict:
        model = self.model_for(role)
        effort = "low" if role == "triage" else config.EXTRACT_EFFORT
        kwargs: dict[str, Any] = dict(
            model=model,
            max_tokens=8000 if role == "triage" else 16000,
            system=system,
            output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
            messages=[{"role": "user", "content": user}],
        )
        if role == "extract" and model in self._FALLBACK_MODELS:
            # If the model declines a batch on policy grounds, the API re-runs it
            # on a fallback model inside the same call instead of returning nothing.
            resp = self.client.beta.messages.create(
                betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs
            )
        else:
            resp = self.client.messages.create(**kwargs)
        return _json_from_response(resp)


class OllamaUnavailable(RuntimeError):
    """Ollama is not running or the model is not installed: stop the run."""


class OllamaBackend:
    """A local model served by Ollama (https://ollama.com), via its /api/chat endpoint."""

    name = "ollama"

    def __init__(self, host: str | None = None, model: str | None = None, session=None):
        self.host = host or config.OLLAMA_HOST
        self.model = model or config.OLLAMA_MODEL
        self.http = session or requests.Session()
        self._think_ok = True  # flipped off if the model has no reasoning mode

    def model_for(self, role: str) -> str:
        return f"ollama/{self.model}"

    def json(self, role: str, system: str, user: str, schema: dict) -> dict:
        think = config.OLLAMA_THINK_TRIAGE if role == "triage" else config.OLLAMA_THINK_EXTRACT
        body = {
            "model": self.model,
            "stream": False,
            "format": schema,  # Ollama constrains decoding to this JSON schema
            "options": {"temperature": 0, "num_ctx": config.OLLAMA_NUM_CTX},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        if self._think_ok:
            # Always explicit: models such as qwen3.5 reason by default when the
            # field is absent, which is ~10x slower and can overflow the context.
            body["think"] = bool(think)
        try:
            resp = self.http.post(f"{self.host}/api/chat", json=body, timeout=config.OLLAMA_TIMEOUT)
        except requests.ConnectionError as exc:
            raise OllamaUnavailable(
                f"Cannot reach Ollama at {self.host}. Start the Ollama app (or `ollama serve`) and retry."
            ) from exc
        if resp.status_code == 404:
            raise OllamaUnavailable(f"Model {self.model!r} is not installed. Run: ollama pull {self.model}")
        if resp.status_code == 400 and "think" in body and "think" in resp.text.lower():
            self._think_ok = False  # this model has no reasoning mode; retry without it
            log.info("%s does not support thinking; continuing without it", self.model)
            return self.json(role, system, user, schema)
        if not resp.ok:
            raise LLMError(f"Ollama HTTP {resp.status_code}: {resp.text[:200]}")
        data = resp.json()
        if data.get("done_reason") == "length":
            raise LLMError(f"Ollama reply hit the {config.OLLAMA_NUM_CTX}-token context limit; "
                           "lower EXTRACT_BATCH or raise NEWSAGENT_OLLAMA_NUM_CTX")
        content = (data.get("message") or {}).get("content", "")
        if not content.strip():
            raise LLMError("Ollama returned an empty reply")
        return json.loads(content)


def make_backend(name: str | None = None):
    name = name or config.LLM_BACKEND
    if name == "anthropic":
        return AnthropicBackend()
    if name == "ollama":
        return OllamaBackend()
    raise ValueError(f"Unknown NEWSAGENT_LLM_BACKEND {name!r}; use ollama, anthropic or auto")


# ---- The two calls -------------------------------------------------------------

def triage(backend, items: list[dict]) -> dict[int, bool]:
    """items: [{id, title, summary}] -> {id: relevant}. Missing ids count as relevant."""
    lines = [f"[{it['id']}] {it['title']}" + (f" — {it['summary'][:200]}" if it.get("summary") else "") for it in items]
    data = backend.json("triage", TRIAGE_SYSTEM, "Headlines:\n" + "\n".join(lines), _triage_schema())
    wanted = {it["id"] for it in items}
    out = {d["id"]: bool(d["relevant"]) for d in data["decisions"] if d["id"] in wanted}
    for it in items:
        out.setdefault(it["id"], True)  # unanswered: let the extraction step decide
    return out


def extract(backend, clusters: list[dict]) -> list[dict]:
    """clusters: [{id, articles: [{outlet, title, summary}]}] -> list of event dicts."""
    blocks = []
    for c in clusters:
        arts = "\n".join(
            f"  - ({a['outlet']}) {a['title']}" + (f" — {a['summary'][:300]}" if a.get("summary") else "")
            for a in c["articles"][:5]
        )
        blocks.append(f"<event cluster_id=\"{c['id']}\">\n{arts}\n</event>")
    user = "Return one event object per cluster_id below.\n\n" + "\n\n".join(blocks)
    data = backend.json("extract", EXTRACT_SYSTEM, user, _extract_schema())
    wanted = {c["id"] for c in clusters}
    seen: set[int] = set()
    out = []
    for e in data["events"]:
        if e["cluster_id"] in wanted and e["cluster_id"] not in seen:
            seen.add(e["cluster_id"])
            out.append(e)
    return out
