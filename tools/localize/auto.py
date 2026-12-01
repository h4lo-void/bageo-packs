"""Automatic pipeline: S2 -> local check -> S3 -> (not pass) S4 -> S3, at most two S4 rounds, then hold.

  auto.py --dir <workdir> [--sync|--batch] [--only ids] [--max-s2 N] [--workers N]

One invocation advances every unit by the steps it can do now (sync: runs to the end; batch: submits or collects once and returns,
rerun later). State: <dir>/auto.json {unit: {phase, round, status, minor}}. pass = no major item, no regression, local check clean.
Units whose findings were reused from the trial (reused_from_trial) are skipped; they live in trial/.
"""
import argparse
import os
import sys
import time

import common as C
import lib as L
import prompts as P
import run_batch as RB
import check_lit

MAX_S4 = 3
BATCH_MAX = 90
OUT = {"s2": "drafts", "s3": "review", "s4": "drafts"}


def load(a):
    units = RB.load_units(a)
    keep = []
    for u in units:
        f = L.read_json(RB.paths(a.dir, "s1", u["id"]))
        if f is None or f.get("reused_from_trial"):
            continue
        keep.append(u)
    return keep


def out_path(a, step, uid):
    return RB.paths(a.dir, step, uid)


def do_check(a, u):
    dp = out_path(a, "s2", u["id"])
    r = check_lit.check(u, RB.entry_of(L.read_json(dp)), L.old_data(u))
    L.write_json(RB.paths(a.dir, "check", u["id"]), r)
    return r


def run_step(a, step, units, st):
    """Sync: run all. Batch: submit (<=90 per batch) or collect once; returns nothing (progress is read from files)."""
    if not units:
        return
    a.force = True
    if a.sync:
        built = RB.reserve_all(step, units, a, False)
        RB.run_sync(step, built, units, a)
        return
    sp = RB.state_path(a, step)
    bst = L.read_json(sp, {"batches": [], "attempts": {}})
    if any(not b["done"] for b in bst["batches"]):
        RB.collect(step, units, a, bst)
        return
    for u in units:
        bst["attempts"][u["id"]] = 0
    for i in range(0, len(units), BATCH_MAX):
        RB.submit_batch(step, units[i:i + BATCH_MAX], a, bst)


def advance(a):
    units = load(a)
    ap = os.path.join(a.dir, "auto.json")
    st = L.read_json(ap, {})
    byid = {u["id"]: u for u in units}
    for u in units:
        s = st.setdefault(u["id"], {"phase": "need_s2", "round": a.start_round, "status": "running", "since": 0, "minor": []})
        if s["phase"] == "need_s2" and os.path.exists(out_path(a, "s2", u["id"])):
            s["phase"], s["since"] = "need_s3", time.time()
        if a.sync and s["phase"].startswith("wait_") and s["status"] == "running":
            s["phase"] = "need_" + s["phase"][5:]
    if not a.sync:
        for step in ("s2", "s3", "s4"):
            waiting = [byid[i] for i, s in st.items() if i in byid and s["status"] == "running" and s["phase"] == "wait_" + step]
            sp = RB.state_path(a, step)
            bst = L.read_json(sp, {"batches": [], "attempts": {}})
            if waiting and any(not b["done"] for b in bst["batches"]):
                RB.collect(step, [byid[i] for i in byid], a, bst)
                bst = L.read_json(sp, bst)
                if all(b["done"] for b in bst["batches"]):
                    for u in waiting:
                        s = st[u["id"]]
                        outp = out_path(a, step, u["id"])
                        fresh = os.path.exists(outp) and os.path.getmtime(outp) > s["since"]
                        if not fresh and bst["attempts"].get(u["id"], 0) >= 3:
                            s["status"], s["note"] = "hold", "%s failed 3 times (see .fail.json)" % step
    for _ in range(12):
        moved = False
        # phase transitions from files
        for uid, s in st.items():
            if uid not in byid or s["status"] != "running":
                continue
            u = byid[uid]
            ph = s["phase"]
            if ph == "wait_s2" and os.path.exists(out_path(a, "s2", uid)) and os.path.getmtime(out_path(a, "s2", uid)) > s["since"]:
                s["phase"], s["since"] = "need_s3", time.time(); moved = True
            elif ph == "wait_s4" and os.path.getmtime(out_path(a, "s4", uid)) > s["since"]:
                s["round"] += 1
                s["phase"], s["since"] = "need_s3", time.time(); moved = True
            elif ph == "wait_s3" and os.path.exists(out_path(a, "s3", uid)) and os.path.getmtime(out_path(a, "s3", uid)) > s["since"]:
                rv = L.read_json(out_path(a, "s3", uid))
                ck = L.read_json(RB.paths(a.dir, "check", uid), {"issues": []})
                s["minor"] = [i for i in rv.get("items", []) if i.get("severity") == "minor"]
                s["last"] = {"major": sum(1 for i in rv.get("items", []) if i.get("severity") == "major"),
                             "regression": bool(rv.get("regression_vs_old")) or any(i.get("regression") for i in rv.get("items", [])),
                             "check_issues": len([i for i in ck.get("issues", []) if i.get("severity") != "note"])}
                if P.review_passes(rv, ck):
                    s["status"] = "pass"
                elif s["round"] >= MAX_S4:
                    s["status"] = "hold"
                else:
                    s["phase"], s["since"] = "need_s4", time.time()
                moved = True
        todo = {"s2": [], "s3": [], "s4": []}
        for uid, s in st.items():
            if uid in byid and s["status"] == "running" and s["phase"].startswith("need_"):
                todo[s["phase"][5:]].append(byid[uid])
        if not any(todo.values()):
            break
        for step in ("s2", "s4", "s3"):
            us = todo[step]
            if not us:
                continue
            if step == "s3":
                for u in us:
                    do_check(a, u)
            if getattr(a, "max_s2", None) and step == "s2":
                us = us[:a.max_s2]
            t0 = time.time()
            for u in us:
                st[u["id"]]["phase"], st[u["id"]]["since"] = "wait_" + step, t0 - 1
            L.write_json(ap, st)
            run_step(a, step, us, st)
            moved = True
        if not a.sync:
            break
    L.write_json(ap, st)
    cnt = {}
    for s in st.values():
        k = s["status"] if s["status"] != "running" else s["phase"]
        cnt[k] = cnt.get(k, 0) + 1
    print("auto:", cnt, "spent $%.2f in flight $%.2f" % (C.spent_total(), C.inflight_total()))
    return st


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    ap.add_argument("--sync", action="store_true")
    ap.add_argument("--batch", action="store_true")
    ap.add_argument("--only")
    ap.add_argument("--max-s2", type=int)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--start-round", type=int, default=0, help="S4 rounds already done for existing drafts")
    a = ap.parse_args()
    a.units = None
    a.dry_run = False
    a.n_search = 8
    a.wait = a.collect = False
    a.cancel = None
    a.force = True
    a.out = C.WORK
    if not (a.sync or a.batch):
        sys.exit("choose --sync or --batch")
    advance(a)


if __name__ == "__main__":
    main()
