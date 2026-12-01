"""Batch / sync runner for the localize pipeline.

  python3 run_batch.py --step s0|s1|s2|s3|s4|check --dir <workdir> [--units manifest.json] [--only id,id]
         [--dry-run] [--sync] [--workers N] [--n-search N] [--focus focus_a|focus_b] [--wait] [--collect] [--cancel BATCH_ID] [--force]

<workdir> holds manifest.json ({"units":[{"id","region","lang","kind"}]}) and gets findings/ drafts/ check/ review/ batches/.
Ledger: every request is reserved (input cap + max output + searches) in ledger.jsonl before it is sent, with its request hash,
batch id and status; the guard counts spent + in-flight reserves + this reserve + buffer against the credit left.
Resume: batch state is kept in <workdir>/batches/<step>.json; rerun with --collect (or --wait). If a submit times out the
runner looks the batch up again instead of resubmitting. Transient errored / expired items are resent at most 2 times;
max_tokens and refusal stop reasons are never retried with identical parameters and are recorded for diagnosis.
The key is read only from a file (see common.py).
"""
import argparse
import concurrent.futures as cf
import csv
import json
import re
import os
import time

import common as C
import lib as L
import prompts as P

DEFAULT_COST = {"s1": 0.60, "s2": 0.25, "s3": 0.30, "s4": 0.30, "s0": 0.01}
SUBDIR = {"s1": "findings", "s2": "drafts", "s3": "review", "s4": "drafts", "check": "check"}


def paths(d, step, uid, focus=None):
    name = ("%s.%s.json" % (uid, focus)) if (step == "s1" and focus) else (uid + ".json")
    return os.path.join(d, SUBDIR[step], name)


def load_units(a):
    mf = a.units or os.path.join(a.dir, "manifest.json")
    units = L.read_json(mf)["units"]
    if a.only:
        keep = set(a.only.split(","))
        units = [u for u in units if u["id"] in keep]
    return units


def p95_cost(step):
    """p95 of the real per-unit cost of a step from spend.csv, or a default (information only; the guard uses reserves)."""
    if not os.path.exists(C.SPEND_CSV):
        return DEFAULT_COST[step]
    per = {}
    with open(C.SPEND_CSV, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r["step"] == step and r["unit"]:
                per[r["unit"]] = per.get(r["unit"], 0.0) + float(r["cost_usd"])
    if len(per) < 3:
        return DEFAULT_COST[step]
    v = sorted(per.values())
    return v[min(len(v) - 1, int(round(0.95 * (len(v) - 1))))]


def entry_of(draft):
    return draft["entry"] if isinstance(draft, dict) and "entry" in draft else draft


def build(step, u, a):
    old = L.old_data(u)
    uid = u["id"]
    focus = getattr(a, "focus", None)
    if step == "s1":
        return P.s1_params(u, a.n_search, old, focus=focus)
    findings = L.read_json(paths(a.dir, "s1", uid, focus))
    if findings is None and focus:
        findings = L.read_json(paths(a.dir, "s1", uid))
    if findings is None:
        raise RuntimeError("no findings for " + uid)
    if step == "s2":
        return P.s2_params(u, old, findings)
    draft = L.read_json(os.path.join(a.dir, "drafts", uid + ".json"))
    check = L.read_json(os.path.join(a.dir, "check", uid + ".json"), {"issues": []})
    if draft is None:
        raise RuntimeError("no draft for " + uid)
    if step == "s3":
        return P.s3_params(u, old, findings, entry_of(draft), check)
    review = L.read_json(os.path.join(a.dir, "review", uid + ".json"), {})
    ext = None
    ep = os.path.join(a.dir, "external", uid + ".md")
    if os.path.exists(ep):
        with open(ep, encoding="utf-8") as f:
            ext = f.read()
    return P.s4_params(u, old, findings, entry_of(draft), check, review, ext)


def parse_json_text(text):
    i, j = text.find("{"), text.rfind("}")
    if i < 0 or j <= i:
        return None
    try:
        return json.loads(text[i : j + 1])
    except ValueError:
        return None


def parse_s1_json(text):
    """Parse one complete JSON object via JSONDecoder.raw_decode + strict full-tail check (never repair brackets)."""
    s = (text or "").strip()
    if not s:
        return None, "empty text"
    # Extract fenced ```json ... ``` block anywhere in text (handles model preamble before code fence).
    fences = re.findall(r"```(?:json)?\s*(.*?)```", s, re.S | re.I)
    candidates = [b.strip() for b in reversed(fences) if "{" in b]
    if candidates:
        s = candidates[0]
    idx = s.find("{")
    if idx < 0:
        return None, "no JSON object start"
    try:
        obj, end = json.JSONDecoder().raw_decode(s, idx)
    except ValueError as e:
        return None, "JSON decode error: %s" % e
    tail = s[end:].strip()
    if tail and tail != "```":
        return None, "trailing non-whitespace after JSON object"
    if not isinstance(obj, dict):
        return None, "root JSON is not an object"
    return obj, None


def validate_s1(obj):
    if not isinstance(obj, dict):
        return ["root is not an object"]
    errs = []
    if not isinstance(obj.get("summary"), str) or not obj["summary"].strip():
        errs.append("missing/invalid summary")
    findings = obj.get("findings")
    if not isinstance(findings, list):
        return errs + ["missing/invalid findings list"]
    if not findings:
        errs.append("empty findings list")
    for idx, f in enumerate(findings):
        p = "findings[%d]" % idx
        if not isinstance(f, dict):
            errs.append("%s: not an object" % p)
            continue
        for req_s in ("topic", "term", "context", "supports_claim", "confidence"):
            if not isinstance(f.get(req_s), str) or not f[req_s].strip():
                errs.append("%s.%s: missing/invalid string" % (p, req_s))
        if f.get("confidence") not in ("high", "medium", "low"):
            errs.append("%s.confidence: invalid %r" % (p, f.get("confidence")))
        for opt_s in ("region_scope", "who", "source_url", "quote"):
            v = f.get(opt_s)
            if v is not None and not isinstance(v, str):
                errs.append("%s.%s: expected string or null" % (p, opt_s))
        lv = f.get("level")
        if lv is not None and not isinstance(lv, (str, int)):
            errs.append("%s.level: expected string, int or null" % p)
    return errs


def _safe_usage(usage):
    if not isinstance(usage, dict):
        return {}
    out = {}
    for k in ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "thinking_tokens"):
        if k in usage:
            out[k] = usage[k]
    if "thinking_tokens" not in out:
        out["thinking_tokens"] = None
    if isinstance(usage.get("server_tool_use"), dict):
        out["server_tool_use"] = {
            "web_search_requests": usage["server_tool_use"].get("web_search_requests", 0) or 0
        }
    return out


def fail_note(a, step, uid, reason, text="", extra=None):
    focus = getattr(a, "focus", None) if step == "s1" else None
    fname = ("%s.%s.fail.json" % (uid, focus)) if focus else (uid + ".fail.json")
    note = {"step": step, "reason": reason, "text_head": text[:1500]}
    if extra:
        note.update(extra)
    L.write_json(os.path.join(a.dir, SUBDIR[step], fname), note)


def process(step, u, a, content, usage, stop=None, request_hash_val=None):
    """Save the result. Handles refusal, max_tokens, no result, bad JSON, schema errors. Returns True when saved."""
    uid = u["id"]
    focus = getattr(a, "focus", None) if step == "s1" else None
    text = C.text_of(content)

    if step == "s1":
        sources = []
        tool_errors = []
        search_result_blocks = 0
        for b in content:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "web_search_tool_result":
                search_result_blocks += 1
                bc = b.get("content")
                if isinstance(bc, list):
                    for r in bc:
                        if isinstance(r, dict) and r.get("url"):
                            sources.append(r["url"])
                elif isinstance(bc, dict) and bc.get("type") == "web_search_tool_result_error":
                    tool_errors.append(bc.get("error_code") or "error")
        sources_returned = sorted(set(sources))
        usage_searches = ((usage or {}).get("server_tool_use") or {}).get("web_search_requests", 0) or 0
        searches = max(usage_searches, search_result_blocks)
        diag = {
            "stop_reason": stop,
            "text_chars": len(text),
            "head_truncated": len(text) > 1500,
            "searches": searches,
            "sources_returned": sources_returned,
            "sources_count": len(sources_returned),
            "usage": _safe_usage(usage),
            "tool_errors": tool_errors,
            "request_hash": request_hash_val,
            "raw_text_tail": text[-1500:] if text else "",
        }
        if stop == "refusal":
            fail_note(a, step, uid, "stop_reason=refusal", text, extra=diag)
            return False
        obj, perr = parse_s1_json(text)
        if obj is None:
            reason = ("stop_reason=max_tokens (%s)" % perr) if stop == "max_tokens" else perr
            fail_note(a, step, uid, reason, text, extra=diag)
            return False
        errs = validate_s1(obj)
        if errs:
            prefix = "stop_reason=max_tokens; schema: " if stop == "max_tokens" else "schema: "
            fail_note(a, step, uid, prefix + "; ".join(errs[:6]), text, extra=diag)
            return False
        src_set = set(sources_returned)
        obj["unit"] = uid
        if u.get("unit_id") and u["unit_id"] != uid:
            obj["unit_id"] = u["unit_id"]
        obj["sources_returned"] = sources_returned
        obj["searches"] = searches
        obj["usage"] = _safe_usage(usage)
        if stop is not None:
            obj["stop_reason"] = stop
        for f in obj.get("findings", []):
            q = f.get("quote")
            if q and len(q.split()) > 25:
                f["quote"] = " ".join(q.split()[:25])
            seen = bool(f.get("source_url")) and f["source_url"] in src_set
            f["url_seen_in_search"] = seen
            if not f.get("source_url"):
                f["confidence"] = "low"
                f["needs_verification"] = True
            elif not seen:
                f["needs_verification"] = True
        url_hits = sum(1 for f in obj["findings"] if f.get("url_seen_in_search"))
        if searches <= 0 or url_hits <= 0:
            prefix = "stop_reason=max_tokens; " if stop == "max_tokens" else ""
            fail_note(a, step, uid, "%sno searches or URL hits (searches=%d, url_hits=%d)" % (prefix, searches, url_hits), text, extra=diag)
            return False
        if stop == "max_tokens":
            obj["salvaged_complete"] = True
        L.write_json(paths(a.dir, "s1", uid, focus), obj)
        return True

    if stop in ("refusal", "max_tokens"):
        fail_note(a, step, uid, "stop_reason=" + stop, text, extra={"stop_reason": stop, "text_chars": len(text), "usage": _safe_usage(usage), "raw_text_tail": text[-1500:] if text else ""})
        return False
    obj = parse_json_text(text)
    if obj is None:
        fail_note(a, step, uid, "no result" if not text.strip() else "no JSON in reply", text)
        return False
    schema = P.REVIEW_SCHEMA if step == "s3" else P.entry_schema(u)
    errs = [e for e in P.validate(schema, obj) if "longer than" not in e and "more than" not in e]
    if errs:
        fail_note(a, step, uid, "schema: " + "; ".join(errs[:6]), text)
        return False
    if step != "s3":
        obj, nerrs = P.normalize_entry(obj)
        if nerrs:
            fail_note(a, step, uid, "structure: " + "; ".join(nerrs[:6]), text)
            return False
    if step in ("s2", "s4"):
        import check_lit
        gone = check_lit.strip_forbidden_avoid(obj)
        if gone:
            obj["auto_removed_avoid"] = gone
    p = paths(a.dir, step, uid)
    if step == "s4" and os.path.exists(p):
        n = 1
        while os.path.exists(p.replace(".json", ".v%d.json" % n)):
            n += 1
        os.replace(p, p.replace(".json", ".v%d.json" % n))
    L.write_json(p, obj)
    return True


def pending(step, units, a):
    focus = getattr(a, "focus", None) if step == "s1" else None
    out = []
    for u in units:
        if os.path.exists(paths(a.dir, step, u["id"], focus)) and not a.force:
            continue
        need = {"s2": "s1", "s3": "s2", "s4": "s3"}.get(step)
        if need and not os.path.exists(paths(a.dir, need, u["id"])):
            continue
        out.append(u)
    return out


def reserve_all(step, units, a, batch):
    """Build every request, guard the sum, write the reserves to the ledger. Returns {unit id: (key, params, reserve)}."""
    built, total = {}, 0.0
    for u in units:
        params = build(step, u, a)
        key = "%s:%s:%s" % (step, u["id"], C.request_hash(params))
        r = C.reserve_usd(params, batch)
        total += r
        built[u["id"]] = (key, params, r)
    C.guard(total, "%s x%d" % (step, len(units)))
    for uid, (key, params, r) in built.items():
        C.ledger_add(key=key, event="reserved", step=step, unit=uid, reserve=round(r, 4), mode="batch" if batch else "sync")
    print("reserved $%.2f for %d requests (in flight now $%.2f)" % (total, len(built), C.inflight_total()))
    return built


def _merge_usage(u1, u2):
    out = {}
    for k in ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"):
        v = ((u1 or {}).get(k) or 0) + ((u2 or {}).get(k) or 0)
        if v:
            out[k] = v
    s1 = ((u1 or {}).get("server_tool_use") or {}).get("web_search_requests", 0) or 0
    s2 = ((u2 or {}).get("server_tool_use") or {}).get("web_search_requests", 0) or 0
    if s1 or s2:
        out["server_tool_use"] = {"web_search_requests": s1 + s2}
    return out


def finish_pause(params, msg, step, uid):
    """Batch result stopped at pause_turn: continue it with ordinary calls."""
    content = list(msg.get("content", []))
    resp, more = C.message(params["model"], step, uid, system=params.get("system"), tools=params.get("tools"),
                           max_tokens=params["max_tokens"], extra=_extra(params),
                           messages=params["messages"] + [{"role": "assistant", "content": content}])
    return content + more, _merge_usage(msg.get("usage"), resp.get("usage")), resp.get("stop_reason")


def _extra(params):
    return {k: v for k, v in params.items() if k in ("output_config", "thinking")} or None


def run_sync(step, built, units, a):
    byid = {u["id"]: u for u in units}

    def one(uid):
        key, params, _r = built[uid]
        u = byid[uid]
        status = "failed"
        req_hash = C.request_hash(params)
        try:
            for attempt in range(3):
                try:
                    resp, content = C.message(params["model"], step, uid, system=params.get("system"), tools=params.get("tools"),
                                              max_tokens=params["max_tokens"], messages=params["messages"], extra=_extra(params))
                    stop = resp.get("stop_reason")
                    if process(step, u, a, content, resp.get("usage"), stop, request_hash_val=req_hash):
                        status = "ok"
                        break
                    if stop in ("max_tokens", "refusal"):
                        status = "needs_diagnosis" if stop == "max_tokens" else "refusal"
                        print("  %s %s stop=%s: skipping identical-param retry (see .fail.json)" % (step, uid, stop), flush=True)
                        break
                    err = "not saved (stop=%s)" % stop
                except (C.ApiError, RuntimeError) as e:
                    err = str(e)[:200]
                print("  %s %s attempt %d: %s" % (step, uid, attempt + 1, err), flush=True)
        finally:
            C.ledger_add(key=key, event="settled", status=status, step=step, unit=uid)
        return uid, status

    with cf.ThreadPoolExecutor(max_workers=a.workers) as ex:
        for uid, st in ex.map(one, list(built)):
            print(step, uid, st, flush=True)


def state_path(a, step):
    focus = getattr(a, "focus", None) if step == "s1" else None
    name = ("%s.%s.json" % (step, focus)) if focus else (step + ".json")
    return os.path.join(a.dir, "batches", name)


def find_lost_batch(since, known):
    """After a submit timeout: look for a batch created after `since` that we do not know yet."""
    try:
        r = C.api("GET", "/v1/messages/batches?limit=20")
    except C.ApiError:
        return None
    for b in r.get("data", []):
        if b["id"] not in known and b.get("created_at", "") >= since:
            return b["id"]
    return None


def submit_batch(step, units, a, state):
    built = reserve_all(step, units, a, True)
    reqs = [{"custom_id": "%s-%s" % (step, uid), "params": params} for uid, (key, params, r) in built.items()]
    since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 5))
    keys = {uid: key for uid, (key, _p, _r) in built.items()}
    try:
        b = C.api("POST", "/v1/messages/batches", {"requests": reqs}, retries=1)
        bid = b["id"]
    except C.ApiError as e:
        if e.code not in (0, 408, 500, 502, 503, 504, 529):
            for key in keys.values():
                C.ledger_add(key=key, event="released", status="submit rejected: %s" % e.code)
            raise
        print("submit uncertain (%s); looking for the batch" % e.code)
        time.sleep(5)
        bid = find_lost_batch(since, {x["id"] for x in state["batches"]})
        if not bid:
            print("batch not found; reserves stay in the ledger until you check the Console or rerun --collect")
            raise
    for uid, key in keys.items():
        C.ledger_add(key=key, event="submitted", batch_id=bid, reserve=round(built[uid][2], 4))
        state["attempts"][uid] = state["attempts"].get(uid, 0) + 1
    state["batches"].append({"id": bid, "units": list(keys), "keys": keys, "done": False})
    L.write_json(state_path(a, step), state)
    print("submitted batch", bid, len(keys), "units")


def collect(step, units, a, state):
    byid = {u["id"]: u for u in units}
    redo = []
    for bt in state["batches"]:
        if bt["done"]:
            continue
        b = C.api("GET", "/v1/messages/batches/" + bt["id"])
        print("batch", bt["id"], b["processing_status"], b.get("request_counts"))
        if b["processing_status"] != "ended":
            continue
        raw = C.api("GET", "/v1/messages/batches/%s/results" % bt["id"], raw=True).decode("utf-8")
        for line in raw.splitlines():
            if not line.strip():
                continue
            o = json.loads(line)
            uid = o["custom_id"].split("-", 1)[1]
            res = o["result"]
            u = byid.get(uid)
            key = bt["keys"].get(uid)
            req_hash = key.rsplit(":", 1)[-1] if key and ":" in key else None
            if res["type"] == "succeeded" and u:
                m = res["message"]
                C.record_spend(step, uid, m["model"], m.get("usage"), mode="batch", batch_id=bt["id"], custom_id=o["custom_id"])
                content, usage, stop = m["content"], m.get("usage"), m.get("stop_reason")
                if stop == "pause_turn":
                    content, usage, stop = finish_pause(build(step, u, a), m, step, uid)
                ok = process(step, u, a, content, usage, stop, request_hash_val=req_hash)
                if ok:
                    C.ledger_add(key=key, event="settled", status="ok", batch_id=bt["id"])
                elif stop in ("max_tokens", "refusal"):
                    diag_status = "needs_diagnosis" if stop == "max_tokens" else "refusal"
                    C.ledger_add(key=key, event="settled", status=diag_status, batch_id=bt["id"])
                    print(" ", diag_status, uid, "(stop=%s, see .fail.json; not retrying)" % stop)
                else:
                    C.ledger_add(key=key, event="settled", status="unusable", batch_id=bt["id"])
                    print("  unusable result", uid, "(see .fail.json)")
                    redo.append(uid)
            else:
                print("  ", uid, res["type"])
                C.ledger_add(key=key, event="released", status=res["type"], batch_id=bt["id"])
                if res["type"] in ("errored", "expired"):
                    redo.append(uid)
        bt["done"] = True
        L.write_json(state_path(a, step), state)
    again = [byid[i] for i in redo if i in byid and state["attempts"].get(i, 0) < 3]
    for i in redo:
        if i in byid and state["attempts"].get(i, 0) >= 3:
            print("  giving up on", i)
    if again:
        submit_batch(step, again, a, state)
    return bool(again)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--step", required=True, choices=["s0", "s1", "s2", "s3", "s4", "check"])
    ap.add_argument("--dir", default=os.path.join(C.WORK, "trial"))
    ap.add_argument("--units")
    ap.add_argument("--only")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--sync", action="store_true")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--n-search", type=int, default=3)
    ap.add_argument("--focus", choices=["focus_a", "focus_b"])
    ap.add_argument("--wait", action="store_true")
    ap.add_argument("--collect", action="store_true")
    ap.add_argument("--cancel")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--out", default=C.WORK)
    a = ap.parse_args()

    if a.cancel:
        r = C.api("POST", "/v1/messages/batches/%s/cancel" % a.cancel, {})
        print("cancel:", r.get("processing_status"))
        return
    if a.step == "s0":
        import s0
        s0.run(a)
        return
    units = load_units(a)
    if a.step == "check":
        import check_lit
        for u in units:
            dp = os.path.join(a.dir, "drafts", u["id"] + ".json")
            if os.path.exists(dp):
                r = check_lit.check(u, entry_of(L.read_json(dp)), L.old_data(u))
                L.write_json(paths(a.dir, "check", u["id"]), r)
                print(u["id"], u["region"], u["lang"], "ok" if r["ok"] else "ISSUES %d" % len(r["issues"]))
        return
    state = L.read_json(state_path(a, a.step), {"batches": [], "attempts": {}})
    if a.collect or (a.wait and any(not b["done"] for b in state["batches"])):
        while True:
            more = collect(a.step, units, a, state)
            if not a.wait or (all(b["done"] for b in state["batches"]) and not more):
                break
            time.sleep(30)
        print("spent so far $%.4f, in flight $%.2f" % (C.spent_total(), C.inflight_total()))
        return
    todo = pending(a.step, units, a)
    print("%s: %d units to do (observed p95/unit $%.3f), spent $%.2f, in flight $%.2f, limit $%.2f" % (
        a.step, len(todo), p95_cost(a.step), C.spent_total(), C.inflight_total(), C.CREDIT_LEFT - C.RESERVE))
    if not todo:
        return
    if a.dry_run:
        reserves = [C.reserve_usd(build(a.step, u, a), not a.sync) for u in todo]
        tot = sum(reserves)
        focus_lbl = " focus=%s" % a.focus if a.focus else ""
        print("dry run (%d units%s): worst-case reserve $%.2f (avg $%.5f/unit); guard would %s" % (
            len(reserves), focus_lbl, tot, (tot / len(reserves)) if reserves else 0.0,
            "pass" if C.spent_total() + C.inflight_total() + tot <= C.CREDIT_LEFT - C.RESERVE else "REFUSE"))
        return
    if a.sync:
        built = reserve_all(a.step, todo, a, False)
        run_sync(a.step, built, todo, a)
    else:
        submit_batch(a.step, todo, a, state)
        if a.wait:
            while collect(a.step, units, a, state) or any(not b["done"] for b in state["batches"]):
                time.sleep(30)
    print("spent so far $%.4f, in flight $%.2f" % (C.spent_total(), C.inflight_total()))


if __name__ == "__main__":
    main()
