"""Data helpers: official language list, banned lists, region/old-entry loading.

Paths come from the environment or the current directory (LOCALIZE_WORK, PACKS_DIR, DATA_RS).
"""
import glob
import json
import os
import re

import common as C

DATA_RS = os.environ.get("DATA_RS") or os.path.join(C.WORK, "ref", "data.rs")
_rs_cache = {}


def _rs():
    if "t" not in _rs_cache:
        with open(DATA_RS, encoding="utf-8") as f:
            _rs_cache["t"] = f.read()
    return _rs_cache["t"]


def _block(name):
    t = _rs()
    i = t.index(name)
    j = t.index("];", i)
    return t[i:j]


def official_langs():
    """code -> {official, name, script, core} (first row wins for a shared code)."""
    out = {}
    for m in re.finditer(r'official: "([^"]+)", code: "([^"]+)", name_en: "([^"]+)", script: Script::(\w+), rtl: (\w+), core: (\w+)', _block("pub const OFFICIAL_LANG_INFO")):
        off, code, name, script, _rtl, core = m.groups()
        out.setdefault(code, {"official": off, "name": name, "script": script, "core": core == "true"})
    return out


def _strs(name):
    blk = _block(name)
    blk = blk[blk.index("=") :]
    return [s for s in re.findall(r'"([^"\n]+)"', blk)]


def banned_lists():
    return {
        "banned": _strs("pub const BANNED"),
        "limiting": _strs("pub const UNSUPPORTED_OR_LIMITING"),
        "arabic": _strs("pub const ARABIC_ACCENTS"),
    }


SCRIPTED = ["必須說", "必须说", "一定要說", "一定要说", "照這句", "照这句", "照著說", "照着说", "照念", "逐字", "一字不改",
            "台詞", "台词", "下一句：", "must say", "say exactly", "word for word", "verbatim", "use this line"]

CORE_ZH = {"zh-CN", "zh-TW", "cmn", "zh"}


def lang_profile(lang):
    """Return (code, display name, writing) for a unit language.
    writing: 'zh-CN' | 'zh-TW' | 'latin/other'."""
    off = official_langs()
    if lang == "zh-CN":
        return "zh-CN", "Mandarin Chinese, Simplified characters (zh-CN)", "zh-CN"
    if lang in ("zh-TW", "cmn", "zh"):
        return "zh-TW", "Mandarin Chinese, Traditional characters (zh-TW)", "zh-TW"
    base = lang.split("-")[0]
    info = off.get(base)
    return base, (info["name"] if info else base), "other"


def rname(r):
    n = r.get("name")
    return n.get("en") if isinstance(n, dict) else n


def region_file(code):
    with open(os.path.join(C.PACKS, "regions", code + ".json"), encoding="utf-8") as f:
        return json.load(f)


def all_regions():
    out = {}
    for p in sorted(glob.glob(os.path.join(C.PACKS, "regions", "*.json"))):
        r = json.load(open(p, encoding="utf-8"))
        out[r["code"]] = r
    return out


def existing_multilang():
    """(region, lang) -> (kind, entry). kind: existing (regions_multilang.json) or research."""
    out = {}
    p = os.path.join(C.PACKS, "regions_multilang.json")
    if os.path.exists(p):
        for e in json.load(open(p, encoding="utf-8"))["entries"]:
            out[(e["region"], e["lang"])] = ("existing", e)
    for p in sorted(glob.glob(os.path.join(C.PACKS, "research", "*", "multilang", "*.json"))):
        e = json.load(open(p, encoding="utf-8"))
        if "region" in e and "lang" in e:
            out.setdefault((e["region"], e["lang"]), ("research", e))
    return out


def old_data(unit):
    """Old data as the base for S2: the entry itself, or the region's own fields."""
    if unit["kind"] == "multilang":
        hit = existing_multilang().get((unit["region"], unit["lang"]))
        if hit:
            e = dict(hit[1])
            e.pop("why_added", None)
            return e
        return None
    r = region_file(unit["region"])
    return {k: r[k] for k in ("habits", "talk_style", "vocab") if k in r}


def read_json(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")
