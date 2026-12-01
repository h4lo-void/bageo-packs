"""S0: coverage list. CLDR language population + existing/research entries + model screening (Haiku, Sonnet, Opus).

Writes <out>/coverage.json and <out>/SUMMARY.md; model answers are cached in <out>/s0/ so a rerun costs nothing.
"""
import concurrent.futures as cf
import json
import os
import urllib.request
import xml.etree.ElementTree as ET

import common as C
import lib as L

CLDR_URL = "https://raw.githubusercontent.com/unicode-org/cldr/main/common/supplemental/supplementalData.xml"
MODELS = ["claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"]
SHORT = {"claude-haiku-5-5": "haiku", "claude-sonnet-5-5": "sonnet", "claude-opus-5-5": "opus"}
DIALECTS = {"yue": "Cantonese", "nan": "Hokkien/Min Nan", "hak": "Hakka", "wuu": "Wu", "gan": "Gan", "hsn": "Xiang", "cdo": "Min Dong",
            "cjy": "Jin", "hnm": "Hainanese"}
CLDR_SHARE, CLDR_PEOPLE = 3.0, 150000
CHINESE_PRIMARY = ("cmn", "zh", "zh-TW", "zh-CN")


def cldr_tree(out):
    p = os.path.join(out, "ref", "supplementalData.xml")
    if not os.path.exists(p):
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with urllib.request.urlopen(CLDR_URL, timeout=120) as r:
            open(p, "wb").write(r.read())
    return ET.parse(p).getroot()


def cldr_territories(root):
    out = {}
    for t in root.iter("territory"):
        if t.get("population") is None or not list(t.iter("languagePopulation")):
            continue
        out[t.get("type")] = {"pop": float(t.get("population")),
                              "langs": [(lp.get("type"), float(lp.get("populationPercent", 0))) for lp in t.iter("languagePopulation")]}
    return out


def primary_base(region):
    lang = region.get("lang", "")
    if lang in CHINESE_PRIMARY:
        return "zh"
    return lang.split("-")[0]


def cldr_candidates(region, terr, official):
    """Return (candidates, excluded). candidates: {lang: {pct, people}}."""
    total, people = 0.0, {}
    for cc in region.get("countries", []):
        t = terr.get(cc.upper())
        if not t:
            continue
        total += t["pop"]
        for lang, pct in t["langs"]:
            people[lang] = people.get(lang, 0.0) + t["pop"] * pct / 100.0
    cand, excl = {}, []
    if not total:
        return cand, excl
    pb = primary_base(region)
    for lang, p in sorted(people.items(), key=lambda kv: -kv[1]):
        share = 100.0 * p / total
        if share < CLDR_SHARE and p < CLDR_PEOPLE:
            continue
        base = lang.split("_")[0]
        if base == pb:
            continue
        if base in DIALECTS:
            excl.append({"lang": lang, "reason": "%s is not on the Gemini Live list (Mandarin only for Chinese)" % DIALECTS[base], "share": round(share, 1)})
            continue
        if base == "zh":
            names = ["zh-CN", "zh-TW"] if lang in ("zh",) else (["zh-TW"] if lang == "zh_Hant" else ["zh-CN"])
        elif base in official:
            names = [base]
        else:
            excl.append({"lang": lang, "reason": "not on the Gemini Live official list", "share": round(share, 1)})
            continue
        for n in names:
            cand[n] = {"share": round(share, 1), "people": int(p)}
    return cand, excl


SCREEN_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["languages", "excluded"], "properties": {
    "languages": {"type": "array", "maxItems": 10, "items": {"type": "object", "additionalProperties": False, "required": ["code", "reason"],
                  "properties": {"code": {"type": "string"}, "reason": {"type": "string", "description": "<=25 words"}}}},
    "excluded": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["name", "reason"],
                 "properties": {"name": {"type": "string"}, "reason": {"type": "string"}}}}}}


def screen_prompt(region, official):
    names = ", ".join("%s=%s" % (c, i["name"]) for c, i in sorted(official.items()))
    return (
        "Region '%s' (%s), countries: %s. Its own main language is '%s' and is already covered. "
        "Which OTHER languages do people there use in everyday phone calls, enough that a call assistant should be able to speak them "
        "(a large or notable minority, a common second language, or a big migrant community)? Choose ONLY from this official list "
        "(code=name): %s. For Chinese use 'zh-CN' (Simplified; mainland-style writing) or 'zh-TW' (Traditional) only. "
        "Mandarin is the only Chinese: no Cantonese, Hokkien, Hakka or other dialects. Up to 8 languages, most important first, "
        "each with a short reason. Put notable languages that are NOT on the list (or are dialects) into 'excluded' with the reason. "
        "Answer only by calling the tool." % (region["code"], L.rname(region), ", ".join(region.get("countries", [])), region.get("lang"), names))


def screen(out, region, model, official):
    p = os.path.join(out, "s0", SHORT[model], region["code"] + ".json")
    got = L.read_json(p)
    if got is not None:
        return got
    resp, content = C.message(model, "s0", "%s:%s" % (region["code"], SHORT[model]), user=screen_prompt(region, official), max_tokens=6000,
                              tools=[{"name": "submit", "description": "Submit the list.", "input_schema": SCREEN_SCHEMA}],
                              tool_choice=({"type": "tool", "name": "submit"} if model == "claude-haiku-5-5" else None))
    obj = None
    for b in content:
        if b.get("type") == "tool_use":
            obj = b["input"]
    if obj is None:
        obj = {"languages": [], "excluded": [], "error": "no tool output"}
    L.write_json(p, obj)
    return obj


def run(a):
    out = a.out
    official = L.official_langs()
    regions = {k: v for k, v in L.all_regions().items() if k != "default"}
    multi = L.existing_multilang()
    if a.dry_run:
        print("s0: %d regions x 3 models (Haiku, Sonnet, Opus); estimate $%.2f" % (len(regions), len(regions) * 0.035))
        return
    C.guard(len(regions) * 0.035, "s0")
    terr = cldr_territories(cldr_tree(out))
    todo = [(r, m) for r in regions.values() for m in MODELS]
    with cf.ThreadPoolExecutor(max_workers=a.workers if a.workers > 4 else 6) as ex:
        list(ex.map(lambda rm: screen(out, rm[0], rm[1], official), todo))

    cov, units, excluded_all = {}, [], []
    for code, r in sorted(regions.items()):
        cand, excl = cldr_candidates(r, terr, official)
        votes = {}
        reasons = {}
        for m in MODELS:
            ans = screen(out, r, m, official)
            for item in ans.get("languages", []):
                c = item["code"]
                c = "zh-CN" if c in ("zh", "cmn") else c
                if c.split("-")[0] == primary_base(r):
                    continue
                votes.setdefault(c, set()).add(SHORT[m])
                reasons.setdefault(c, item["reason"])
            for e in ans.get("excluded", []):
                excl.append({"lang": e["name"], "reason": "%s (%s)" % (e["reason"], SHORT[m])})
        rows = {}
        for (reg, lang), (kind, e) in multi.items():
            if reg == code:
                rows[lang] = {"lang": lang, "tag": kind}
        for lang, c in cand.items():
            if lang not in rows:
                v = votes.get(lang, set())
                rows[lang] = {"lang": lang, "tag": "new"}
        for lang, v in votes.items():
            if lang in rows:
                continue
            if lang.split("-")[0] not in official and lang not in ("zh-CN", "zh-TW"):
                excl.append({"lang": lang, "reason": "proposed by %s but not on the official list" % "/".join(sorted(v))})
                continue
            if v & {"sonnet", "opus"}:
                # the base is CLDR + existing + research; models only fill gaps, so a model-only language is never "new"
                rows[lang] = {"lang": lang, "tag": "borderline"}
            else:
                excl.append({"lang": lang, "reason": "only Haiku proposed it (no CLDR, no Sonnet/Opus)"})
        for lang, row in rows.items():
            row["region"] = code
            row["cldr"] = cand.get(lang)
            row["strict_cldr"] = bool(cand.get(lang)) and cand[lang]["share"] >= CLDR_SHARE and cand[lang]["people"] >= CLDR_PEOPLE
            row["models"] = sorted(votes.get(lang, []))
            if lang in reasons:
                row["reason"] = reasons[lang]
            base = lang if lang in ("zh-CN", "zh-TW") else lang.split("-")[0]
            if base not in official and lang not in ("zh-CN", "zh-TW"):
                row["problem"] = "language is not on the official list (%s)" % row["tag"]
            if lang.split("-")[0] == primary_base(r) and not lang.startswith("zh"):
                row["problem"] = "duplicates the region's own main language"
            units.append(row)
        seen = set()
        ex2 = []
        for e in excl:
            k = (e["lang"], e["reason"])
            if k not in seen:
                seen.add(k)
                ex2.append(e)
        cov[code] = {"name": L.rname(r), "primary_lang": r.get("lang"), "units": sorted(x["lang"] for x in rows.values()), "excluded": ex2}
        excluded_all.extend(dict(e, region=code) for e in ex2)
    counts = {}
    for u in units:
        counts[u["tag"]] = counts.get(u["tag"], 0) + 1
    result_strict = sum(1 for u in units if u["tag"] == "new" and u.get("strict_cldr"))
    result = {"new_with_share_and_people_both_over_threshold": result_strict, "source": "CLDR supplementalData (languagePopulation, share>=3% or people>=150k) + regions_multilang.json + research/2026-11-22/multilang + Haiku/Sonnet/Opus screening",
              "regions": len(regions), "primary_units": len(regions), "multilang_units": len(units), "counts": counts,
              "units": units, "regions_detail": cov}
    L.write_json(os.path.join(out, "coverage.json"), result)
    lines = ["# Coverage summary", "", "Regions: %d (each also has its own main-language unit). Second-language units: %d (%s)." % (
        len(regions), len(units), ", ".join("%s %d" % kv for kv in sorted(counts.items()))), "",
        "One line per region: kept languages [tag] | excluded (reason).", ""]
    for code, d in sorted(cov.items()):
        keep = ", ".join("%s[%s]" % (x["lang"], x["tag"]) for x in sorted((u for u in units if u["region"] == code), key=lambda x: x["lang"])) or "-"
        exs = "; ".join("%s: %s" % (e["lang"], e["reason"][:80]) for e in d["excluded"][:6]) or "-"
        lines.append("- **%s** (%s, main %s): %s | excluded: %s" % (code, d["name"], d["primary_lang"], keep, exs))
    open(os.path.join(out, "SUMMARY.md"), "w", encoding="utf-8").write("\n".join(lines) + "\n")
    print("coverage:", result["counts"], "multilang units", len(units), "spent so far $%.4f" % C.spent_total())
