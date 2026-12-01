"""Shared helpers for the localize pipeline: API calls, price table, spend ledger.

Secrets: the API key is read only from a file (env ANTHROPIC_KEY_FILE, default ./key)
and is never printed or logged. Paths come from env or the current directory.
"""
import csv
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request

BASE = "https://api.anthropic.com"
VERSION = "2023-06-01"

WORK = os.environ.get("LOCALIZE_WORK") or os.getcwd()
KEY_FILE = os.environ.get("ANTHROPIC_KEY_FILE") or os.path.join(WORK, "key")
PACKS = os.environ.get("PACKS_DIR") or os.path.join(WORK, "bageo-packs")
SPEND_CSV = os.path.join(WORK, "spend.csv")

# Guard numbers (US$). Set LOCALIZE_CREDIT_LEFT to the credit you have left (0 = the guard refuses everything).
CREDIT_LEFT = float(os.environ.get("LOCALIZE_CREDIT_LEFT", "0"))
RESERVE = 10.0

# Price source: https://platform.claude.com/docs/en/about-claude/pricing , read 2026-12-01.
# US$ per million tokens, standard (synchronous) rates. Batch = 50 percent of input/output.
# Haiku 5.5 has a higher tier when a single prompt is over 100,000 tokens (5x).
PRICE_SOURCE = "platform.claude.com/docs/en/about-claude/pricing 2026-12-01"
PRICES = {
    "claude-haiku-5-5": {"in": 0.10, "out": 0.50, "cache_read": 0.01, "cache_write": 0.125},
    "claude-sonnet-5-5": {"in": 2.0, "out": 10.0, "cache_read": 0.10, "cache_write": 2.5},
    "claude-opus-5-5": {"in": 4.0, "out": 20.0, "cache_read": 0.20, "cache_write": 5.0},
    "claude-fable-5-2": {"in": 8.0, "out": 40.0, "cache_read": 0.20, "cache_write": 10.0},
}
SEARCH_USD = 0.01  # US$10 per 1,000 searches; not discounted in Batch (docs: priced the same)

_lock = threading.Lock()


class ApiError(Exception):
    def __init__(self, code, body):
        super().__init__("HTTP %s: %s" % (code, body[:600]))
        self.code = code
        self.body = body


def _key():
    with open(KEY_FILE, "r", encoding="utf-8") as f:
        return f.read().strip()


def api(method, path, body=None, timeout=900, retries=5, raw=False):
    url = BASE + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    last = None
    for attempt in range(retries):
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("x-api-key", _key())
        req.add_header("anthropic-version", VERSION)
        req.add_header("content-type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                payload = r.read()
                return payload if raw else json.loads(payload.decode("utf-8"))
        except urllib.error.HTTPError as e:
            text = e.read().decode("utf-8", "replace")
            if e.code in (408, 409, 429, 500, 502, 503, 504, 529):
                last = ApiError(e.code, text)
                time.sleep(min(60, 3 * (2 ** attempt)))
                continue
            raise ApiError(e.code, text)
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last = ApiError(0, str(e))
            time.sleep(min(60, 3 * (2 ** attempt)))
    raise last


def cost_of(model, usage, batch=False):
    p = PRICES[model]
    u = usage or {}
    i = u.get("input_tokens", 0) or 0
    o = u.get("output_tokens", 0) or 0
    cw = u.get("cache_creation_input_tokens", 0) or 0
    cr = u.get("cache_read_input_tokens", 0) or 0
    s = ((u.get("server_tool_use") or {}).get("web_search_requests", 0)) or 0
    tier = 5.0 if (model == "claude-haiku-5-5" and (i + cw + cr) > 100000) else 1.0
    c = (i * p["in"] + o * p["out"] + cw * p["cache_write"] + cr * p["cache_read"]) * tier / 1e6
    if batch:
        c *= 0.5
    return c + s * SEARCH_USD


FIELDS = ["ts", "step", "unit", "model", "mode", "batch_id", "custom_id", "input", "output",
          "cache_write", "cache_read", "searches", "cost_usd"]


def record_spend(step, unit, model, usage, mode="sync", batch_id="", custom_id=""):
    u = usage or {}
    c = cost_of(model, u, batch=(mode == "batch"))
    row = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "step": step, "unit": unit, "model": model,
        "mode": mode, "batch_id": batch_id, "custom_id": custom_id,
        "input": u.get("input_tokens", 0) or 0, "output": u.get("output_tokens", 0) or 0,
        "cache_write": u.get("cache_creation_input_tokens", 0) or 0,
        "cache_read": u.get("cache_read_input_tokens", 0) or 0,
        "searches": ((u.get("server_tool_use") or {}).get("web_search_requests", 0)) or 0,
        "cost_usd": "%.6f" % c,
    }
    with _lock:
        new = not os.path.exists(SPEND_CSV)
        with open(SPEND_CSV, "a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=FIELDS)
            if new:
                w.writeheader()
            w.writerow(row)
    return c


def spent_total():
    if not os.path.exists(SPEND_CSV):
        return 0.0
    with open(SPEND_CSV, encoding="utf-8") as f:
        return sum(float(r["cost_usd"]) for r in csv.DictReader(f))


def guard(extra, label=""):
    """Refuse when spent + in-flight reserve + this reserve would eat the safety reserve."""
    limit = CREDIT_LEFT - RESERVE
    spent, flight = spent_total(), inflight_total()
    if spent + flight + extra > limit:
        print("GUARD: refuse %s: spent %.2f + in flight %.2f + reserve %.2f > limit %.2f" % (label, spent, flight, extra, limit))
        sys.exit(3)


def text_of(content):
    return "".join(b.get("text", "") for b in content if b.get("type") == "text")


def message(model, step, unit, system=None, user="", max_tokens=1024, tools=None, tool_choice=None,
            max_continue=6, timeout=900, extra=None, messages=None):
    """Synchronous call; follows pause_turn; records spend for every round. Returns (final_response, merged_content)."""
    base = messages or [{"role": "user", "content": user}]
    msgs = base
    content_all = []
    resp = None
    for _ in range(max_continue + 1):
        body = {"model": model, "max_tokens": max_tokens, "messages": msgs}
        if system:
            body["system"] = system
        if tools:
            body["tools"] = tools
        if tool_choice:
            body["tool_choice"] = tool_choice
        if extra:
            body.update(extra)
        resp = api("POST", "/v1/messages", body, timeout=timeout)
        record_spend(step, unit, model, resp.get("usage"))
        content_all.extend(resp.get("content", []))
        if resp.get("stop_reason") == "pause_turn":
            msgs = base + [{"role": "assistant", "content": list(content_all)}]
            continue
        break
    return resp, content_all


# ---------------------------------------------------------------- in-flight ledger
import hashlib

LEDGER = os.path.join(WORK, "ledger.jsonl")
IN_TOK_PER_CHAR = 0.5          # conservative: one token per two characters of the request
SEARCH_RESULT_TOKENS = 25000   # input tokens one web search can add to later rounds


def request_hash(params):
    return hashlib.sha256(json.dumps(params, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def reserve_usd(params, batch=False):
    """Worst case for one request: input cap + max output + searches."""
    p = PRICES[params["model"]]
    searches = sum(t.get("max_uses", 0) for t in params.get("tools", []) if str(t.get("type", "")).startswith("web_search"))
    in_tok = len(json.dumps(params, ensure_ascii=False)) * IN_TOK_PER_CHAR + searches * SEARCH_RESULT_TOKENS
    c = (in_tok * p["in"] + params["max_tokens"] * p["out"]) / 1e6
    if batch:
        c *= 0.5
    return c + searches * SEARCH_USD


def ledger_add(**kw):
    kw["ts"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    with _lock:
        with open(LEDGER, "a", encoding="utf-8") as f:
            f.write(json.dumps(kw, ensure_ascii=False) + "\n")


def ledger_state():
    st = {}
    if os.path.exists(LEDGER):
        with open(LEDGER, encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                e = json.loads(line)
                cur = st.setdefault(e["key"], {})
                cur.update({k: v for k, v in e.items() if k != "key"})
    return st


def inflight_total():
    """Reserved or submitted but not yet settled/released."""
    return sum(v.get("reserve", 0.0) for v in ledger_state().values() if v.get("event") in ("reserved", "submitted"))