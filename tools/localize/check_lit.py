"""Literal checks for a draft entry (no API calls). Usage: check_lit.py <manifest> <dir>  (or imported)."""
import os
import sys
import unicodedata

import lib as L
import prompts as P

try:
    import opencc  # optional (pip: opencc-python-reimplemented); PYTHONPATH may point at a deps folder
    _T2S = opencc.OpenCC("t2s")
    _S2T = opencc.OpenCC("s2t")
except Exception:  # pragma: no cover
    _T2S = _S2T = None

CANTONESE_HOKKIEN = list("唔冇係佢嘅咗哋啲喺嚟睇乜咁嘢噉咩袂毋佮")
SCRIPT_RANGES = {
    "Devanagari": ("DEVANAGARI",), "Arabic": ("ARABIC",), "Cyrillic": ("CYRILLIC",), "Thai": ("THAI",),
    "Hangul": ("HANGUL",), "Japanese": ("CJK", "HIRAGANA", "KATAKANA"), "Han": ("CJK",), "Bengali": ("BENGALI",),
    "Tamil": ("TAMIL",), "Telugu": ("TELUGU",), "Greek": ("GREEK",), "Hebrew": ("HEBREW",), "Armenian": ("ARMENIAN",),
    "Myanmar": ("MYANMAR",), "Ethiopic": ("ETHIOPIC",), "Khmer": ("KHMER",), "Lao": ("LAO",), "Georgian": ("GEORGIAN",),
    "Gurmukhi": ("GURMUKHI",), "Malayalam": ("MALAYALAM",), "Kannada": ("KANNADA",),
    "Gujarati": ("GUJARATI",), "Odia": ("ORIYA",), "Sinhala": ("SINHALA",),
}


# characters OpenCC s2t rewrites (吃->喫, 台->臺 ...) although the plain form is also correct Traditional (Taiwan writes 吃到飽, 台北)
VALID_TRAD = set("吃台里后只干周面系谷朱云")
BARE_PARTICLES = set("啦 咯 嘛 喔 哦 啊 呢 吧 呀 哇 噢 lah lor meh leh hor sia loh lei ah la lo wor".split())
GENERIC_USE = set("我们 我們 你们 你們 他们 而已 自己 什么 什麼 因为 因為 所以 但是 可以 知道 谢谢 謝謝 好的 不好意思 the and".split())


def strip_forbidden_avoid(draft):
    """Drop lexicon.avoid items that contain a call-forbidden word. Returns the removed items."""
    lists = L.banned_lists()
    words = [w.lower() for k in ("banned", "limiting", "arabic") for w in lists[k]] + [w.lower() for w in L.SCRIPTED]
    lx = draft.get("lexicon", {})
    keep, gone = [], []
    for a in lx.get("avoid", []):
        (gone if any(w in a.lower() for w in words) else keep).append(a)
    if gone:
        lx["avoid"] = keep
    return gone


def _in_cell(phrase, cell):
    """True when the whole phrase appears unchanged in the talk_style cell of the same who/level (word boundaries for spaced scripts)."""
    import re
    text = " ".join(str(v) for v in (cell or {}).values())
    p = phrase.strip().rstrip("~～!！.。…, ")
    if not p:
        return False
    if any(ord(c) > 0x250 for c in p):
        return p in text
    return re.search(r"(?<!\w)" + re.escape(p) + r"(?!\w)", text, re.I) is not None


def _norm(s):
    return unicodedata.normalize("NFKC", s).lower().strip().rstrip("。.!！?？,，~…、 ")


def has_simplified(text):
    """A character that only exists in Simplified (per-character test, so phrase-level OpenCC variants do not count)."""
    return any(_S2T.convert(c) != c and _T2S.convert(c) == c and c not in VALID_TRAD for c in text)


def has_traditional(text):
    return any(_T2S.convert(c) != c and _S2T.convert(c) == c for c in text)


def _names(s):
    out = []
    for ch in s:
        if ch.isalpha():
            try:
                out.append(unicodedata.name(ch))
            except ValueError:
                pass
    return out


def _is_ascii_word(s):
    return all(ord(c) < 128 for c in s)


def _walk_text(d, path=""):
    if isinstance(d, str):
        yield path, d
    elif isinstance(d, dict):
        for k, v in d.items():
            yield from _walk_text(v, path + "." + k if path else k)
    elif isinstance(d, list):
        for i, v in enumerate(d):
            yield from _walk_text(v, "%s[%d]" % (path, i))


def check(u, draft, old=None):
    issues = []

    def bad(field, msg, sev="fix"):
        issues.append({"field": field, "severity": sev, "issue": msg})

    code, _n, writing = L.lang_profile(u["lang"])
    off = L.official_langs()
    lists = L.banned_lists()
    pmax, shown = P.phrase_limits(u)
    zh_lang = writing in ("zh-CN", "zh-TW")
    script = off.get(code, {}).get("script", "Latin")

    if u["kind"] == "multilang" and code not in off and writing == "other":
        bad("lang", "language code %s is not on the official list" % code, "block")
    # lengths
    h = draft.get("habits", {})
    if len(h.get("en", "")) > 420: bad("habits.en", "over 420 chars (%d)" % len(h["en"]))
    if len(h.get("zh", "")) > 190: bad("habits.zh", "over 190 chars (%d)" % len(h["zh"]))
    for who, lv in draft.get("talk_style", {}).items():
        for k, c in lv.items():
            if len(c.get("en", "")) > 200: bad("talk_style.%s.%s.en" % (who, k), "over 200 chars (%d)" % len(c["en"]))
            if len(c.get("zh", "")) > 90: bad("talk_style.%s.%s.zh" % (who, k), "over 90 chars (%d)" % len(c["zh"]))
    if "hello" in draft and isinstance(draft["hello"], dict):
        for hk, lim in (("hello", 30), ("hello_again", 60)):
            hv = draft["hello"].get(hk, "") or ""
            if len(hv) > lim:
                bad("hello." + hk, "over %d chars" % lim)
            if "{" in hv or "}" in hv:
                bad("hello." + hk, "hello must not contain placeholders")
    # phrases
    for who, lv in draft.get("phrases", {}).items():
        seen = {}
        for k in P.LEVELS:
            cell = lv.get(k, [])
            f = "phrases.%s.%s" % (who, k)
            if len(cell) > P.PHRASE_CELL_MAX: bad(f, "more than %d phrases (%d)" % (P.PHRASE_CELL_MAX, len(cell)))
            if sum(len(x) for x in cell[:3]) > shown: bad(f, "phrases total %d > %d chars" % (sum(len(x) for x in cell[:3]), shown))
            if len({_norm(x) for x in cell}) != len(cell): bad(f, "duplicate inside the cell")
            for x in cell:
                fx = f + ":" + x
                if len(x) > pmax: bad(fx, "over %d chars" % pmax)
                if "{" in x or "}" in x: bad(fx, "contains a brace")
                nx = _norm(x)
                if nx in seen and seen[nx] != k: bad(fx, "also used at level %s" % seen[nx])
                seen.setdefault(nx, k)
                x_chk = x.rstrip()
                while x_chk.endswith("...") or x_chk.endswith("…"):
                    x_chk = x_chk[:-3] if x_chk.endswith("...") else x_chk[:-1]
                if any(c in x_chk for c in "。.;；") or len(x.split()) > 4: bad(fx, "looks like a sentence, not a filler")
                if x and _in_cell(x, draft.get("talk_style", {}).get(who, {}).get(k, {})): bad(fx, "the whole phrase appears in the same talk_style cell")
                if x.strip().rstrip("~～!！.。…, ").lower() in BARE_PARTICLES: bad(fx, "bare sentence-final particle is not a standalone phrase")
                if zh_lang and any(c.isascii() and c.isalpha() for c in unicodedata.normalize("NFKC", x)):
                    bad(fx, "Chinese phrase contains Latin letters")
                if script != "Latin" and writing == "other":
                    if u["region"] == "pk" and code == "pa":
                        ranges = ("ARABIC", "GURMUKHI")
                    elif code == "sr":
                        ranges = ("CYRILLIC", "LATIN")
                    else:
                        ranges = SCRIPT_RANGES.get(script, ())
                    nm = _names(x)
                    if nm and not any(any(n.startswith(r) for r in ranges) for n in nm):
                        bad(fx, "phrase is not written in the %s script" % ("Arabic/Gurmukhi" if (u["region"] == "pk" and code == "pa") else script))
                if script == "Latin" and writing == "other":
                    if any(not n.startswith("LATIN") for n in _names(x)):
                        bad(fx, "phrase contains non-Latin letters in a Latin-script language")
    # lexicon
    lx = draft.get("lexicon", {})
    use, avoid = lx.get("use", []), lx.get("avoid", [])
    if len(use) > 24: bad("lexicon.use", "more than 24")
    if len(avoid) > 12: bad("lexicon.avoid", "more than 12")
    if set(use) & set(avoid): bad("lexicon", "use/avoid overlap: %s" % sorted(set(use) & set(avoid)))
    for w in use + avoid:
        if len(w) > 24: bad("lexicon:" + w, "over 24 chars")
    if len(set(use)) != len(use): bad("lexicon.use", "duplicates")
    for w in use:
        if w in GENERIC_USE: bad("lexicon.use:" + w, "generic word, not locally characteristic")
    # banned and dialect and script
    forbidden = [(w, "banned") for w in lists["banned"]] + [(w, "limiting") for w in lists["limiting"]] + \
                [(w, "arabic accent") for w in lists["arabic"]] + [(w, "scripted") for w in L.SCRIPTED]
    for path, text in _walk_text(draft):
        if path in ("changes",) or path.startswith("provenance"):
            continue
        for ch in "[]【】<>&":
            if ch in text:
                bad(path, "contains forbidden char '%s'" % ch)
                break
        low = text.lower()
        for w, why in forbidden:
            if w.lower() in low:
                bad(path, "%s term '%s'" % (why, w))
        if writing in ("zh-CN", "zh-TW") or path.endswith(".zh") or path.startswith("habits.zh"):
            hit = [c for c in CANTONESE_HOKKIEN if c in text.replace("關係", "").replace("关係", "")]
            if hit and (path.startswith(("phrases", "lexicon")) or path.endswith(".zh") or path.startswith("habits.zh")):
                bad(path, "Cantonese/Hokkien character(s) %s" % "".join(hit))
        if _T2S is not None and (path.startswith(("phrases", "lexicon")) or path.endswith(".zh") or path.startswith("habits.zh")):
            if writing == "zh-CN" and (path.startswith(("phrases", "lexicon")) or u["lang"] == "zh-CN"):
                if has_traditional(text):
                    bad(path, "traditional characters in a Simplified entry")
            elif writing == "zh-TW" and path.startswith(("phrases", "lexicon")):
                if has_simplified(text):
                    bad(path, "simplified characters in a Traditional entry")
            elif u["lang"] != "zh-CN" and path.endswith(".zh") and path.startswith(("talk_style", "habits")):
                if has_simplified(text) and not has_traditional(text):
                    bad(path, "Simplified characters in a Traditional zh field")
    # placeholders in cells
    for path, text in _walk_text(draft.get("talk_style", {})):
        if text.count("{") != text.count("}"): bad(path, "unbalanced braces")
    # same text as old data
    if old and old.get("talk_style") == draft.get("talk_style"):
        bad("talk_style", "unchanged from old data", "note")
    return {"unit": u["id"], "ok": not any(i["severity"] != "note" for i in issues), "converter": _T2S is not None, "issues": issues}


def main():
    import json
    mf, d = sys.argv[1], sys.argv[2]
    units = json.load(open(mf, encoding="utf-8"))["units"]
    for u in units:
        dp = os.path.join(d, "drafts", u["id"] + ".json")
        if not os.path.exists(dp):
            continue
        r = check(u, L.read_json(dp), L.old_data(u))
        L.write_json(os.path.join(d, "check", u["id"] + ".json"), r)
        print(u["id"], u["region"], u["lang"], "ok" if r["ok"] else "ISSUES %d" % len(r["issues"]))


if __name__ == "__main__":
    main()
