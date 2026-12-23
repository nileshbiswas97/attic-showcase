"""The only module that talks to the Anthropic API. Every call is priced and logged.

first_read(): one call, no tools, JSON guaranteed by the schema.
research():   the web pass — search/fetch, answers in a fixed text template
              (forced JSON can't be combined with search citations).

Claude Haiku 5.5 does both since 15 Nov 2026. It thinks by default (blocks are read by type, never by
position), takes `effort`, and has no server-side refusal fallback — a decline is a ModelError.
"""

import json
import re
import time
from datetime import datetime, timezone

import anthropic

from config import ANTHROPIC_API_KEY, DATA, LONG_PROMPT, PRICES, RESEARCH_EFFORT, WEB_SEARCH_USD

client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY, max_retries=3)

# Sonnet/Opus 5.5 can decline under safety classifiers; "default" re-runs a declined
# request on Anthropic's recommended fallback model instead of returning the refusal.
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class ModelError(Exception):
    pass


def cost_of(model, usage, searches=0):
    p = PRICES.get(model) or PRICES["claude-sonnet-5-5"]
    limit, times = LONG_PROMPT.get(model, (None, 1))
    if not limit or usage["input"] + usage["cache_write"] + usage["cache_read"] <= limit:
        times = 1
    return times * (usage["input"] * p["i"] + usage["cache_write"] * p["w"] + usage["cache_read"] * p["r"]
                    + usage["output"] * p["o"]) / 1e6 + searches * WEB_SEARCH_USD


def _usage(resp):
    u = resp.usage
    tools = getattr(u, "server_tool_use", None)
    return {"input": u.input_tokens or 0, "output": u.output_tokens or 0,
            "cache_write": getattr(u, "cache_creation_input_tokens", 0) or 0,
            "cache_read": getattr(u, "cache_read_input_tokens", 0) or 0,
            "searches": (getattr(tools, "web_search_requests", 0) or 0) if tools else 0,
            "fetches": (getattr(tools, "web_fetch_requests", 0) or 0) if tools else 0}


def log(kind, model, usage, cost, extra=None):
    DATA.mkdir(parents=True, exist_ok=True)
    row = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "kind": kind,
           "model": model, **usage, "usd": round(cost, 6), **(extra or {})}
    with open(DATA / "usage.jsonl", "a") as f:
        f.write(json.dumps(row) + "\n")


def _create(model, **kw):
    """Sonnet/Opus go through the beta endpoint so the refusal fallback is on."""
    if model.startswith(("claude-sonnet-5", "claude-opus-5")):
        return client.beta.messages.create(model=model, betas=[FALLBACK_BETA],
                                           extra_body={"fallbacks": "default"}, **kw)
    return client.messages.create(model=model, **kw)


def first_read(model, system, content, schema, tag="", effort="low"):
    output_config = {"format": {"type": "json_schema", "schema": schema}}
    if model != "claude-haiku-4-5":              # Haiku 4.5 doesn't take effort; it just runs
        output_config["effort"] = effort
    t0 = time.time()
    resp = _create(model, max_tokens=8000,
                   system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                   messages=[{"role": "user", "content": content}],
                   output_config=output_config)
    secs = time.time() - t0
    if resp.stop_reason == "refusal":
        raise ModelError(f"{model} declined the item")
    if resp.stop_reason == "max_tokens":
        raise ModelError(f"{model} ran out of room before finishing")
    text = next(b.text for b in resp.content if b.type == "text")
    usage = _usage(resp)
    cost = cost_of(model, usage)
    log("first_read", model, usage, cost, {"tag": tag, "secs": round(secs, 1)})
    return json.loads(text), usage, cost, secs


def research(model, item_text, first, reason, tag="", mode="check", today=""):
    """Up to a few searches, then the fixed template. Handles pause_turn.
    mode="lookup": his question, answered from the web for a card · "answer": the same, for a chat reply
    with no card · "check": verify a claim in something he shared."""
    from prompts import CHECK_TASK, LOOKUP_TASK, RESEARCH, RESEARCH_CHAT
    tools = [{"type": "web_search_20260209", "name": "web_search", "max_uses": 3},
             {"type": "web_fetch_20260209", "name": "web_fetch", "max_uses": 2, "max_content_tokens": 6000}]
    task = (CHECK_TASK if mode == "check" else LOOKUP_TASK).format(reason=reason)
    template = RESEARCH_CHAT if mode == "answer" else RESEARCH
    user = (template.format(task=task, today=today or datetime.now().strftime("%-d %B %Y")) +
            "\n\nWHAT HE SENT:\n" + item_text +
            "\n\nTHE FIRST DRAFT (written without the web):\n" + json.dumps(first, ensure_ascii=False, indent=1))
    messages = [{"role": "user", "content": user}]
    total = {"input": 0, "output": 0, "cache_write": 0, "cache_read": 0, "searches": 0, "fetches": 0}
    seen_urls, errors, t0 = [], [], time.time()
    for _ in range(4):
        resp = _create(model, max_tokens=12000, tools=tools, messages=messages,
                       output_config={"effort": RESEARCH_EFFORT})
        for k, v in _usage(resp).items():
            total[k] += v
        for b in resp.content:                       # every page it actually looked at
            if b.type == "web_search_tool_result" and isinstance(b.content, list):
                seen_urls += [(r.title, r.url) for r in b.content if getattr(r, "url", None)]
            elif b.type in ("web_search_tool_result", "web_fetch_tool_result") and \
                    getattr(b.content, "error_code", None):     # errors come back as HTTP 200 + an error block
                errors.append(f"{b.type.split('_')[1]}: {b.content.error_code}")
        if resp.stop_reason == "pause_turn":
            messages = [{"role": "user", "content": user}, {"role": "assistant", "content": resp.content}]
            continue
        break
    secs = time.time() - t0
    if resp.stop_reason == "refusal":
        raise ModelError(f"{model} declined to research the item")
    # cited passages arrive as separate text blocks — joined with nothing, or a sentence breaks mid-line
    text = "".join(b.text for b in resp.content if b.type == "text")
    cost = cost_of(model, total, total["searches"])
    log(mode, model, total, cost, {"tag": tag, "secs": round(secs, 1), "tool_errors": errors})
    return {**parse_research(text), "tool_errors": errors}, total, cost, secs, seen_urls


def parse_research(text):
    def grab(label):
        m = re.search(rf"^{label}:\s*(.+)$", text, re.M)
        return m.group(1).strip() if m else ""
    def block(label):                       # a field that may run over several lines, up to the next LABEL:
        m = re.search(rf"^{label}:[ \t]*(.*?)(?=^[A-Z]{{4,8}}:|\Z)", text, re.S | re.M)
        return " ".join(m.group(1).split()) if m else ""
    detail_m = re.search(r"^DETAIL:\s*\n(.*?)(?=^SOURCES:|\Z)", text, re.S | re.M)
    detail = [p.strip() for p in re.split(r"\n\s*\n", detail_m.group(1).strip())] if detail_m else []
    sources = []
    src_m = re.search(r"^SOURCES:\s*\n(.*)\Z", text, re.S | re.M)
    for line in (src_m.group(1).splitlines() if src_m else []):
        m = re.match(r"\s*-\s*(.+?)\s*\|\s*(https?://\S+)", line)
        if m:
            sources.append({"label": m.group(1), "url": m.group(2)})
    verdict = grab("VERDICT").split()[0].lower() if grab("VERDICT") else ""
    return {"verdict": verdict if verdict in ("up", "down", "none", "warn") else "warn",
            "title": grab("TITLE"), "body": grab("BODY"), "reply": block("REPLY") or grab("TEASER"),
            "nudge": grab("NUDGE"),
            "detail": [d for d in detail if d],
            "sources": sources, "raw": text}
