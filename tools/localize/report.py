"""Trial report: per unit S3 verdict, check issues, costs; p50/p95 and a recomputed total. Usage: report.py <dir>"""
import csv
import json
import os
import sys

import common as C
import lib as L


def pct(v, q):
    v = sorted(v)
    return v[min(len(v) - 1, int(round(q * (len(v) - 1))))] if v else 0.0


def main():
    d = sys.argv[1] if len(sys.argv) > 1 else "trial"
    since = sys.argv[2] if len(sys.argv) > 2 else ""   # only spend rows of the final run (ts >= since)
    units = L.read_json(os.path.join(d, "manifest.json"))["units"]
    ids = {u["id"] for u in units}
    cost, search, toks = {}, {}, {}
    with open(C.SPEND_CSV, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r["unit"] in ids and r["step"] in ("s1", "s2", "s3", "s4") and r["ts"] >= since:
                k = (r["unit"], r["step"])
                cost[k] = cost.get(k, 0.0) + float(r["cost_usd"])
                search[k] = search.get(k, 0) + int(r["searches"])
                t = toks.setdefault(k, [0, 0])
                t[0] += int(r["input"]); t[1] += int(r["output"])
    rows = []
    for u in units:
        i = u["id"]
        rv = L.read_json(os.path.join(d, "review", i + ".json"), {})
        ck = L.read_json(os.path.join(d, "check", i + ".json"), {})
        fd = L.read_json(os.path.join(d, "findings", i + ".json"), {})
        c = {s: cost.get((i, s), 0.0) for s in ("s1", "s2", "s3")}
        rows.append({"id": i, "unit": "%s/%s" % (u["region"], u["lang"]), "kind": u["kind"], "s3": rv.get("verdict", "?"),
                     "regression": rv.get("regression_vs_old"), "check_issues": len([x for x in ck.get("issues", []) if x["severity"] != "note"]),
                     "findings": len(fd.get("findings", [])), "urls_seen": sum(1 for x in fd.get("findings", []) if x.get("url_seen_in_search")),
                     "searches": search.get((i, "s1"), 0), "s1": round(c["s1"], 3), "s2": round(c["s2"], 3), "s3_cost": round(c["s3"], 3),
                     "total": round(sum(c.values()), 3), "s1_in": toks.get((i, "s1"), [0, 0])[0], "s1_out": toks.get((i, "s1"), [0, 0])[1],
                     "s2_in": toks.get((i, "s2"), [0, 0])[0], "s2_out": toks.get((i, "s2"), [0, 0])[1],
                     "s3_in": toks.get((i, "s3"), [0, 0])[0], "s3_out": toks.get((i, "s3"), [0, 0])[1]})
    tot = [r["total"] for r in rows]
    stats = {}
    for k in ("s1", "s2", "s3_cost", "total", "searches"):
        v = [r[k] for r in rows]
        stats[k] = {"mean": round(sum(v) / len(v), 3), "p50": round(pct(v, 0.5), 3), "p95": round(pct(v, 0.95), 3)}
    for k in ("s1_in", "s1_out", "s2_in", "s2_out", "s3_in", "s3_out"):
        v = [r[k] for r in rows]
        stats[k] = {"mean": int(sum(v) / len(v)), "p50": int(pct(v, 0.5)), "p95": int(pct(v, 0.95))}
    cov = L.read_json("coverage.json", {})
    counts = cov.get("counts", {})
    prim = cov.get("primary_units", 91)
    out = {"rows": rows, "stats": stats, "spent_total": round(C.spent_total(), 2)}
    # recomputation: units = primary + existing + research + new (+ borderline as an option); S4 on 35 percent
    mean = stats["total"]["mean"]
    p95 = stats["total"]["p95"]
    s1, s2, s3 = stats["s1"]["mean"], stats["s2"]["mean"], stats["s3_cost"]["mean"]
    n_base = prim + counts.get("existing", 0) + counts.get("research", 0) + counts.get("new", 0)
    n_all = n_base + counts.get("borderline", 0)
    calc = {}
    for n in (4, 6, 8):
        # batch halves token cost; searches are not discounted: S1(n) = out_tokens + n * (input per search) ... linear in n
        per = s1 * n / 8.0
        for label, nu in (("base", n_base), ("with_borderline", n_all)):
            sync_total = nu * (per + s2 + s3)
            calc["n=%d %s (%d units)" % (n, label, nu)] = {"sync": round(sync_total, 1),
                                                           "batch_est": round(nu * (per * 0.55 + s2 * 0.5 + s3 * 0.5) + nu * 0.35 * (s2 + s3) * 0.5, 1)}
    out["recalc"] = calc
    out["units_base"] = n_base
    out["units_all"] = n_all
    L.write_json(os.path.join(d, "REPORT.json"), out)
    print("%-4s %-10s %-9s %-5s chk fnd url srch   s1    s2    s3   total" % ("id", "unit", "kind", "S3"))
    for r in rows:
        print("%-4s %-10s %-9s %-5s %3d %3d %3d %4d %5.2f %5.2f %5.2f %6.2f" % (r["id"], r["unit"], r["kind"], r["s3"], r["check_issues"], r["findings"],
              r["urls_seen"], r["searches"], r["s1"], r["s2"], r["s3_cost"], r["total"]))
    print(json.dumps(stats, indent=0))
    print(json.dumps(calc, indent=0))


if __name__ == "__main__":
    main()
