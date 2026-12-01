"""Prompts, JSON schemas and request builders for the localize pipeline (steps s1-s4).

S2/S3/S4 use structured outputs (output_config.format json_schema) instead of forced tool calls
(Sonnet/Opus/Fable reject tool_choice type tool/any). The reply text is parsed and validated locally.
"""
import json

import lib as L

S1_MODEL = "claude-haiku-5-5"
# Reference only — S2/S3/S4 must NOT be sent to the Claude API (run via local models instead).
S2_MODEL = "claude-opus-5-5"
S3_MODEL = "claude-fable-5-2"
S4_MODEL = "claude-opus-5-5"
SEARCH_TOOL = {"type": "web_search_20250305", "name": "web_search"}
LEVELS = ["1", "2", "3", "4", "5"]
PHRASE_CELL_MAX = 3


def unit_label(u):
    code, name, writing = L.lang_profile(u["lang"])
    rf = L.region_file(u["region"])
    what = "the region's own main language" if u["kind"] == "region" else "a second language spoken there"
    return ("Region code '%s' (%s; countries: %s). Language: %s [%s], %s." % (
        u["region"], L.rname(rf), ", ".join(rf.get("countries", [])), name, code, what))


def phrase_limits(u):
    """(max chars per phrase, max chars for the shown phrases together)."""
    _c, _n, writing = L.lang_profile(u["lang"])
    return (10, 24) if writing in ("zh-CN", "zh-TW") else (24, 48)


def zh_script_for(u):
    return "Simplified" if u["lang"] == "zh-CN" else "Traditional"


def api_schema(schema):
    """Structured outputs accept only a subset of JSON Schema: drop length/count constraints (checked locally)."""
    drop = {"minItems", "maxItems", "maxLength", "minLength", "minimum", "maximum"}
    if isinstance(schema, dict):
        return {k: api_schema(v) for k, v in schema.items() if k not in drop}
    if isinstance(schema, list):
        return [api_schema(x) for x in schema]
    return schema


def output_config(schema):
    return {"format": {"type": "json_schema", "schema": api_schema(schema)}}


def validate(schema, obj, path="$"):
    """Small local validator (type, required, additionalProperties, enum, maxItems, maxLength). Returns a list of errors."""
    errs = []
    t = schema.get("type")
    if t == "object":
        if not isinstance(obj, dict):
            return ["%s: not an object" % path]
        for k in schema.get("required", []):
            if k not in obj:
                errs.append("%s: missing %s" % (path, k))
        props = schema.get("properties", {})
        for k, v in obj.items():
            if k in props:
                errs += validate(props[k], v, path + "." + k)
            elif schema.get("additionalProperties") is False:
                errs.append("%s: unexpected %s" % (path, k))
    elif t == "array":
        if not isinstance(obj, list):
            return ["%s: not an array" % path]
        if "maxItems" in schema and len(obj) > schema["maxItems"]:
            errs.append("%s: more than %d items" % (path, schema["maxItems"]))
        for i, x in enumerate(obj):
            errs += validate(schema.get("items", {}), x, "%s[%d]" % (path, i))
    elif t == "string":
        if not isinstance(obj, str):
            return ["%s: not a string" % path]
        if "maxLength" in schema and len(obj) > schema["maxLength"]:
            errs.append("%s: longer than %d" % (path, schema["maxLength"]))
        if "enum" in schema and obj not in schema["enum"]:
            errs.append("%s: not in enum" % path)
    elif t == "boolean" and not isinstance(obj, bool):
        errs.append("%s: not a boolean" % path)
    return errs


# ---------------------------------------------------------------- S1
S1_SYSTEM = (
    "You are a careful sociolinguistic researcher for a phone-call assistant's regional speech database. "
    "Everything you use is public information. Use the web_search tool to find evidence of how people in this "
    "region really speak in the given language: everyday vocabulary that differs from other regions, words to avoid "
    "because they sound like another region, common fillers/particles/response words, and notable casual vs formal markers. "
    "Do not include any personal names, phone numbers or accounts. "
    "Only Mandarin counts as Chinese (no Cantonese, Hokkien, Hakka etc.). Never invent a source: every finding needs a "
    "real URL you actually saw in search results and a short verbatim quote of at most 20 words "
    "(at most 70 characters for Chinese, Japanese, or other no-space scripts). "
    "If you cannot find evidence, say so with confidence 'low' and no URL. "
    "When done, reply with ONE JSON object and nothing else (no markdown fences)."
)

S1_FORMAT = {
    "unit": "<id>",
    "summary": "1 concise sentence overview of what makes this region+language distinctive",
    "findings": [{
        "topic": "lexicon_use | lexicon_avoid | filler | register | other",
        "term": "ONE word or short phrase, in the language itself (one finding per term)",
        "context": "<=12 words: how/when it is used or contrast word",
        "region_scope": "this region only / also other regions (name them) / not region-specific",
        "level": "1-5 or null (1 casual ... 5 business)",
        "who": "persona | assistant | both | null",
        "supports_claim": "<=12 words: exact claim this source supports",
        "confidence": "high | medium | low",
        "source_url": "https://... or null",
        "quote": "<=20 words (<=70 chars for CJK) verbatim from the source, or null",
    }],
}


def _compact_old_for_s1(old, focus=None):
    """Keep only the most relevant old-data fields for S1, capped at 1,200 chars."""
    if not old:
        return "(none)"
    if isinstance(old, dict):
        priority = ["habits", "vocab", "lexicon", "hello"]
        if focus == "focus_a":
            priority = ["delivery", "delivery_key", "readback"] + priority
        elif focus == "focus_b":
            priority = ["fraud"] + priority
        else:
            priority = priority + ["delivery", "readback", "fraud"]
        compact = {}
        for k in priority:
            if k not in old:
                continue
            v = old[k]
            if k == "habits" and isinstance(v, dict) and "en" in v:
                compact[k] = v["en"]
            else:
                compact[k] = v
        if not compact and isinstance(old.get("talk_style"), dict):
            ts = {}
            for who in ("persona", "assistant"):
                wobj = old["talk_style"].get(who)
                if isinstance(wobj, dict):
                    sample = {}
                    for lv in ("1", "5"):
                        if isinstance(wobj.get(lv), dict) and "en" in wobj[lv]:
                            sample[lv] = wobj[lv]["en"]
                    if sample:
                        ts[who] = sample
            if ts:
                compact["talk_style_sample"] = ts
        raw = json.dumps(compact if compact else old, ensure_ascii=False)
    else:
        raw = json.dumps(old, ensure_ascii=False)
    if len(raw) > 1200:
        return raw[:1197] + "..."
    return raw


def s1_params(u, n_search=3, old=None, focus=None):
    eff_focus = focus or u.get("focus")
    if eff_focus not in (None, "focus_a", "focus_b"):
        raise ValueError("unknown S1 focus: %r" % eff_focus)
    n_search = int(n_search or 3)
    max_findings = 6 if eff_focus in ("focus_a", "focus_b") else 8
    max_tokens = int(u.get("s1_max_tokens") or 6000)

    if eff_focus == "focus_a":
        focus_note = (
            "\n\nFOCUS A (practical call logistics; DO NOT repeat generic greetings): "
            "Search specifically for authentic everyday local spoken terms and conventions across:\n"
            "(1) Food delivery & parcel/courier drop-off/sign-off (where to leave parcels: concierge/guardhouse/locker/doorstep, pickup codes, cash-on-delivery);\n"
            "(2) Appointments & scheduling (medical/clinic registration, restaurant reservations, repair/technician visits, rescheduling/cancelling);\n"
            "(3) Reading numbers, phone numbers, dates, and addresses aloud on the phone (special digit readings, grouping, word order)."
        )
    elif eff_focus == "focus_b":
        focus_note = (
            "\n\nFOCUS B (service, polite refusal, public anti-scam markers; DO NOT repeat generic greetings): "
            "Search specifically for authentic everyday local spoken terms and conventions across:\n"
            "(1) Banking, telecom/carrier, utility, and government customer service (reaching a human agent, identity verification, OTP/billing, lost card/service);\n"
            "(2) Polite, natural local ways to decline sales pitches, telemarketers, real-estate agents, or brokers without sounding rude;\n"
            "(3) Publicly documented phone-scam keywords, pretext scripts, and warning markers from official anti-fraud advisories or news (public info only)."
        )
    elif u.get("wave_d_scenarios") or u.get("deep_wave_c"):
        focus_note = (
            "\n\nCALL SCENARIO FOCUS (DO NOT repeat broad generic greetings): "
            "Prioritize high-frequency phone-call vocabulary (delivery/courier, appointments, customer service, polite sales refusal, "
            "number/address readback, and region-specific lexical contrasts)."
        )
    else:
        focus_note = ""

    display_uid = u.get("unit_id") or u["id"]
    old_txt = _compact_old_for_s1(old, eff_focus)
    user = (
        "Unit id: %s\n%s\n\nRelevant old data (compact; keep unless evidence contradicts it):\n%s\n\n"
        "Search at most %d times for high-value regional evidence (local vocabulary, words to avoid, fillers/particles, "
        "or notable casual vs formal markers). Do NOT try to fill all 10 role/level slots; only report levels/roles with clear evidence. "
        "Return at most %d findings (fewer is fine when evidence is thin), one term per finding. "
        "Keep summary to 1 sentence, context <=12 words, supports_claim <=12 words, quote <=20 words "
        "(<=70 chars for Chinese/Japanese/no-space scripts), and keep narration between searches minimal.%s\nJSON shape:\n%s"
        % (display_uid, unit_label(u), old_txt, n_search, max_findings, focus_note,
           json.dumps(S1_FORMAT, ensure_ascii=False, indent=1))
    )
    tool = dict(SEARCH_TOOL)
    tool["max_uses"] = n_search
    return {
        "model": S1_MODEL,
        "max_tokens": max_tokens,
        "thinking": {"type": "disabled"},
        "system": S1_SYSTEM,
        "tools": [tool],
        "messages": [{"role": "user", "content": user}],
    }


# ---------------------------------------------------------------- S2
def _cell_schema(desc):
    return {"type": "object", "additionalProperties": False, "required": ["en", "zh"],
            "properties": {"en": {"type": "string", "maxLength": 200, "description": desc + " English text (<=200 characters)."},
                           "zh": {"type": "string", "maxLength": 90, "description": desc + " Chinese text (<=90 characters)."}}}


WHOS = ["persona", "assistant"]


def entry_schema(u):
    """Flat schema (small compiled grammar): talk_style and phrases are lists of 10 items (who x level).
    normalize_entry() turns the reply into the nested form of the data files."""
    pmax, _shown = phrase_limits(u)
    props = {
        "habits": {"type": "object", "additionalProperties": False, "required": ["en", "zh"],
                   "properties": {"en": {"type": "string", "maxLength": 420}, "zh": {"type": "string", "maxLength": 190}}},
        "talk_style": {"type": "array", "description": "exactly 10 items: who persona/assistant x level 1..5",
                       "items": {"type": "object", "additionalProperties": False, "required": ["who", "level", "en", "zh"],
                                 "properties": {"who": {"type": "string", "enum": WHOS}, "level": {"type": "string", "enum": LEVELS},
                                                "en": {"type": "string", "maxLength": 200, "description": "<=200 characters"},
                                                "zh": {"type": "string", "maxLength": 90, "description": "<=90 characters"}}}},
        "phrases": {"type": "array", "description": "exactly 10 items: who x level; items = 0 to 3 natural fillers, [] when none is natural",
                    "items": {"type": "object", "additionalProperties": False, "required": ["who", "level", "items"],
                              "properties": {"who": {"type": "string", "enum": WHOS}, "level": {"type": "string", "enum": LEVELS},
                                             "items": {"type": "array", "maxItems": PHRASE_CELL_MAX, "items": {"type": "string", "maxLength": pmax}}}}},
        "lexicon": {"type": "object", "additionalProperties": False, "required": ["use", "avoid"],
                    "properties": {"use": {"type": "array", "maxItems": 24, "items": {"type": "string", "maxLength": 24}},
                                   "avoid": {"type": "array", "maxItems": 12, "items": {"type": "string", "maxLength": 24}}}},
        "provenance": {"type": "array", "description": "For each lexicon item, phrase and habit claim you changed or added: where it came from.",
                       "items": {"type": "object", "additionalProperties": False, "required": ["item", "source"],
                                 "properties": {"item": {"type": "string"}, "source": {"type": "string", "description": "URL from the findings, or 'old'"}}}},
        "changes": {"type": "string", "maxLength": 800, "description": "What changed vs the old data and why."},
    }
    req = ["habits", "talk_style", "phrases", "lexicon", "provenance", "changes"]
    if u["kind"] == "multilang":
        props["hello"] = {"type": "object", "additionalProperties": False, "required": ["hello", "hello_again"],
                          "properties": {"hello": {"type": "string", "maxLength": 30}, "hello_again": {"type": "string", "maxLength": 60}}}
        req.append("hello")
    return {"type": "object", "additionalProperties": False, "required": req, "properties": props}


def normalize_entry(flat):
    """Flat reply -> nested entry. Returns (entry, errors); errors when a who/level combination is missing or repeated."""
    errs = []
    ts = {w: {} for w in WHOS}
    ph = {w: {} for w in WHOS}
    for c in flat.get("talk_style", []):
        if c["level"] in ts[c["who"]]:
            errs.append("talk_style %s %s repeated" % (c["who"], c["level"]))
        ts[c["who"]][c["level"]] = {"en": c["en"], "zh": c["zh"]}
    for c in flat.get("phrases", []):
        if c["level"] in ph[c["who"]]:
            errs.append("phrases %s %s repeated" % (c["who"], c["level"]))
        ph[c["who"]][c["level"]] = list(c["items"])
    for w in WHOS:
        for k in LEVELS:
            if k not in ts[w]:
                errs.append("talk_style %s %s missing" % (w, k))
            if k not in ph[w]:
                errs.append("phrases %s %s missing" % (w, k))
    out = dict(flat)
    out["talk_style"], out["phrases"] = ts, ph
    return out, errs

SG_MY_NOTES = (
    "- Regional notes for Singapore (sg) and Malaysia (my), from a local-speaker review. "
    "Singapore Mandarin: the 'verb + 先' pattern ('等一下先', '我看一下先') is typical at casual levels 1-3 (describe it in habits; it is not a phrase on its own). "
    "Singapore English: 'noted' is the standard level 3-5 acknowledgement; 'paiseh' belongs ONLY to the English group (never in Chinese or Malay entries) and only at levels 1-2. "
    "Division of labour of particles (casual levels only, never stacked in one sentence): lah = warmth/emphasis, lor = matter-of-fact acceptance, leh = gentle suggestion, meh = mild skepticism; "
    "none of them at levels 4-5 and never lor in a question. "
    "'bereh' is a Kelantan/East-coast Malay dialect word: never use it for Singapore, and not as a national default for Malaysia. "
    "Singapore Malay: 'pemerintah' (not Malaysian 'kerajaan'), a sentence-final soft 'eh' is local. "
    "Malaysian Mandarin: words like 得不得空 / 几个钟 are used by Malaysian Chinese but may be dialect-derived; keep them only if the findings show they are ordinary local Mandarin, otherwise use 有空吗 / 几个小时. "
    "Extra words from reviewers (e.g. 按钱, 脚车, 花园, 塞车, 过后, 做工, 食阁) are accepted only when a finding source or well-known common knowledge supports them for THIS region.\n")


COMMON_NOTES = (
    "- General rules learned from reviews. "
    "(1) talk_style cells give direction only: never put verbatim sample lines back into them ('such as ...'); for relaying a message just say the assistant will pass it to {owner}. "
    "(2) Short standalone exclamations or responses that locals really say alone (e.g. 'beleza', 'Tiguidou', 'que bom') are valid phrases even if they carry '!'; local words that are correct (e.g. 吃到飽 in Taiwan) stay. "
    "(3) Relay, note-taking, promising or courtesy sentences are NEVER phrases: 'I will pass it on', 'I'll note that', 'thank you for informing', 'con mucho gusto', 'nanti saya beritahu', and an assistant 'OK' used as a promise. "
    "A thanks-word that would be inserted when nobody thanked (muchas gracias, appreciate it) is not a phrase either. "
    "(4) Never reverse a rule of the old data without a source (e.g. Taiwan keeps avoiding 物業, Brazil keeps conta corrente and the telecom plano, Quebec: vous with strangers first and tu once they switch, Malay aku/kau only at level 1 and saya from level 2). "
    "(5) In gendered languages (Hindi, Portuguese, Arabic, ...) phrases must not contain masculine-only verb forms for the speaker; use neutral forms. "
    "(6) Scope every word the same way everywhere: habits, talk_style and phrases must agree on which levels may use it (a casual-only word is not recommended at formal levels, pronoun ladders match), and habits.en and habits.zh must say the same thing. "
    "(7) lexicon.use holds only place-specific things (not particles, greetings, thanks, fillers or words that need level gating; those go into habits with their levels). "
    "(8) In provenance mark an item 'old' only if it is really in the old data. "
    "(9) The call prompt sees habits but NOT lexicon, so key local words must be in habits, as short clauses, not only in lexicon.\n")


def regional_notes(u):
    return COMMON_NOTES + (SG_MY_NOTES if u["region"] in ("sg", "my") else "")


def s2_system(u):
    lists = L.banned_lists()
    pmax, shown = phrase_limits(u)
    _c, _n, writing = L.lang_profile(u["lang"])
    zs = zh_script_for(u)
    script_rule = {
        "zh-CN": "The language is Mandarin: phrases, lexicon and habits.zh use SIMPLIFIED characters only; use local words (not Taiwan/other-region words) directly.",
        "zh-TW": "The language is Mandarin: phrases and lexicon use TRADITIONAL characters only; use local words directly.",
    }.get(writing, "Phrases and lexicon are written in the language's own script exactly as people say them, not in Chinese or English translation.")
    hello_rule = (
        "- hello (multilang only): hello.hello MUST be <=30 characters (a short phone-answering greeting in the local language, e.g. \"Hello?\" / \"Allô ?\" / \"喂？\"); "
        "hello.hello_again MUST be <=60 characters (a short check-in asking if the caller is still there, e.g. \"Hello, still there?\"). "
        "NEVER put {owner} or any placeholder in hello, and NEVER write a full assistant introduction.\n"
        if u["kind"] == "multilang" else ""
    )
    return (
        "You write one entry of a regional speech database for a phone-call AI assistant. Reply with ONE JSON object matching the required schema and nothing else.\n"
        "Rules:\n"
        + hello_rule
        + "- Base: the old data is the base. Keep its facts unless the research findings give a sourced reason to change them. "
        "Do not overturn old data without a source URL from the findings; list every changed/added lexicon item and phrase in provenance.\n"
        "- KEEP OLD CONTENT: every domain word, example word and fact in the old data (habits, vocab, talk_style examples, lexicon) must still be present in the new entry "
        "(in habits, lexicon.use/avoid, or as a phrase when it is a natural short response), unless a findings source URL contradicts it; then name the dropped item and the URL in provenance. "
        "Do not silently drop old items to make room.\n"
        "- habits.en MUST be <=420 characters and habits.zh <=190 characters (count them; spaces and punctuation count). One dense summary of local usage (words to say, words not to say). "
        "Compress the wording, never the old words. Frame word lists as 'when the topic comes up, prefer...' (never as words to force in), and mark casual-only words as casual (levels 1-3). "
        "Describe how sentence-final particles (e.g. 啦 咯 lah lor) are used HERE in habits, with the levels where they fit. "
        "habits.zh and talk_style.*.zh are written in %s Chinese.\n"
        "- talk_style (a list of 10 items, one per who x level): 5 levels for 'persona' (owner speaking for themself) and 'assistant' (speaking for the owner), level 1 = very casual "
        "friend talk ... level 5 = crisp business. en <=200 chars, zh <=90 chars. Give DIRECTION only (situation, tone, register, pace, address forms); "
        "NEVER give fixed lines to recite, no quoted sample sentences, no '(e.g. ...)' examples, no words like must say / verbatim / script / line. "
        "Levels must progress clearly. Keep the {owner} placeholder where it is natural (assistant cells usually mention {owner}).\n"
        "- phrases (a list of 10 items, one per who x level): for each, 0 to 3 short standalone responses or fillers that a local really says ALONE at that register, in the language itself, each backed by the findings or old data. "
        "A bare sentence-final particle (啦 咯 嘛 喔 哦 啊, lah lor meh leh hor sia, etc.) is NEVER a phrase: nobody says it alone. Write short responses people say on their own "
        "(e.g. for Singapore Mandarin: 'OK 可以', '噢这样'; for Singapore English a short response such as 'can lah' is allowed), and put how particles are used into habits. "
        "A phrase is never a relay or action sentence (e.g. 'I will pass it on to the owner later'): that is a full sentence. Fewer is better than padded: when you find no natural short response for a level (typical for levels 4 and 5) leave that list EMPTY ([]); never pad with polite full sentences or stock courtesy lines. "
        "Each <=%d characters; the cell's items together <=%d characters. Most natural first. "
        "No duplicates inside a cell or across levels 1..5 of the same who (ignoring case and trailing punctuation). No scripted lines; no placeholders or braces. "
        "Do not repeat words that appear in the talk_style cell text. Phrases and the talk_style/habits text of the same cell must not contradict each other "
        "(e.g. if talk_style says 'never a single bare word', no bare single word in that cell's phrases; if a level says no particles, none in its phrases).\n"
        "- lexicon.use: up to 24 words with real local character (<=24 chars each): words that differ from other regions or are typical of this place. Do NOT list generic words of the language (e.g. 我们, 而已). "
        "lexicon.avoid: up to 12 specific words/forms of other regions that locals would not say; no vague or generic words; remove any avoid item that contains one of the forbidden words below. Only items supported by findings or old data.\n"
        "- %s\n"
        "- Only Gemini-Live supported languages: Mandarin only for Chinese (no Cantonese/Hokkien/Hakka/Sichuanese words or sentences: not 唔 冇 佢 嘅 咗 哋 etc.). "
        "Particles like 啦 咯 嘛 喔 哦 啊 are fine in Mandarin. lah/lor/meh/can-style English particles belong only to Singapore/Malaysia English. "
        "Never mix in another language's fillers (e.g. Japanese fillers in an English call).\n"
        "- Phrases must avoid these forbidden words: %s\n"
        "- Also never write: %s\n"
        "- Do not write personal names, phone numbers, accounts. Public info only.\n"
        "- If evidence for a field is thin, keep the old value rather than inventing.\n"
        % (zs, pmax, shown, script_rule, "; ".join(lists["banned"]), "; ".join(lists["limiting"] + lists["arabic"][:12]))
        + regional_notes(u))


def s2_params(u, old, findings):
    fj = json.dumps(findings, ensure_ascii=False)
    user = ("Unit: %s\n%s\n\nOLD DATA (base):\n%s\n\nRESEARCH FINDINGS (with sources):\n%s\n\nReturn the complete entry as JSON."
            % (u["id"], unit_label(u), json.dumps(old, ensure_ascii=False) if old else "(none: this is a new entry; write all cells from the findings)", fj[:60000]))
    code, _n, writing = L.lang_profile(u["lang"])
    script = L.official_langs().get(code, {}).get("script", "Latin")
    mt = 12000 if writing != "other" or script == "Latin" else 16000   # Indic/Arabic/other scripts use many more tokens
    oc = output_config(entry_schema(u))
    oc["effort"] = "medium"
    return {"model": S2_MODEL, "max_tokens": mt, "system": s2_system(u), "output_config": oc,
            "messages": [{"role": "user", "content": user}]}


# ---------------------------------------------------------------- S3 review
REVIEW_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["summary", "regression_vs_old", "items"],
    "properties": {
        "summary": {"type": "string", "description": "<=400 characters"},
        "regression_vs_old": {"type": "boolean", "description": "true if the draft is worse than the old data anywhere (must equal: any item has regression=true)"},
        "items": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                  "required": ["field", "severity", "regression", "issue", "suggestion"],
                  "properties": {"field": {"type": "string"},
                                 "severity": {"type": "string", "enum": ["major", "minor"], "description": "major = wrong, unsafe, unusable or contradicts rules; minor = taste, uncertainty, small polish"},
                                 "regression": {"type": "boolean", "description": "true if this item is worse than the old data"},
                                 "issue": {"type": "string"}, "suggestion": {"type": "string"}}}},
    }}


def review_passes(review, check):
    """Pass = no major item, no regression, local literal check clean (minor items are only recorded)."""
    items = review.get("items", [])
    if any(i.get("severity") == "major" for i in items):
        return False
    if review.get("regression_vs_old") or any(i.get("regression") for i in items):
        return False
    return not [i for i in (check or {}).get("issues", []) if i.get("severity") != "note"]

S3_SYSTEM = (
    "You independently review a draft entry of a regional speech database used by a phone-call AI. Judge: (1) are the local words real "
    "and truly local to THIS region+language (no other region's wording mixed in, e.g. Taiwan words in Singapore Mandarin); "
    "(2) do talk_style levels 1->5 progress clearly from casual to business, and do the persona/assistant roles differ; "
    "(3) do fillers fit their level's register and look like things people actually say ALONE, not bare sentence-final particles (啦 咯 lah lor...), recited scripts or padded courtesy sentences (empty cells are fine), "
    "and do the phrases agree with the same cell's talk_style and with habits; "
    "(3b) are old domain words, example words and facts kept unless a source contradicts them, is lexicon.use free of generic words (我们, 而已) and lexicon.avoid free of vague words; "
    "(4) dialect sentences (Cantonese/Hokkien etc.), unsupported languages or fillers of another language; "
    "(5) is it worse than the old data anywhere; (6) is any claim unsupported by the findings' sources. "
    "List each problem as one item with severity 'major' (wrong, unsafe, unusable, a rule broken, or something old that was lost) or 'minor' (taste, uncertainty, small polish; minor items are only logged and never block). "
    "Set regression=true on an item only when the draft is genuinely worse than the old data there; regression_vs_old is true when any item has regression=true. "
    "Review rules: do NOT ask for verbatim example lines to be put back into talk_style (direction only); short exclamations people say alone (beleza, Tiguidou, que bom) are valid phrases; "
    "do not require the two roles to have different short responses; do not demand courtesy sentences back (thank-you or 'con mucho gusto' lines are not phrases); "
    "relay/note/promise sentences as phrases, masculine-only verb forms in gendered languages, and habits vs talk_style vs phrases scope conflicts ARE major. "
    "Report a problem only if it matters for a real phone call; do not list nitpicks as major. A relay or action sentence such as 'I will pass it to the owner later' is a full sentence, not a filler, so a phrase like that is major. Be specific and brief. "
    "You cannot browse; judge from the findings and your own knowledge, and flag uncertainty with severity 'note'. "
    "Reply with ONE JSON object matching the schema and nothing else.")


def s3_params(u, old, findings, draft, check):
    user = ("Unit: %s\n%s\n\nOLD DATA:\n%s\n\nFINDINGS (sources):\n%s\n\nDRAFT:\n%s\n\nLOCAL SCRIPT CHECK:\n%s\n\nReturn the review as JSON."
            % (u["id"], unit_label(u), json.dumps(old, ensure_ascii=False) if old else "(none)",
               json.dumps(findings, ensure_ascii=False)[:40000], json.dumps(draft, ensure_ascii=False), json.dumps(check, ensure_ascii=False)))
    oc = output_config(REVIEW_SCHEMA)
    oc["effort"] = "medium"
    return {"model": S3_MODEL, "max_tokens": 7000, "system": S3_SYSTEM, "output_config": oc,
            "messages": [{"role": "user", "content": user}]}


def s4_params(u, old, findings, draft, check, review, external=None):
    base = s2_params(u, old, findings)
    code, _n, writing = L.lang_profile(u["lang"])
    script = L.official_langs().get(code, {}).get("script", "Latin")
    base["max_tokens"] = 20000 if writing != "other" or script == "Latin" else 24000
    if external:
        base["messages"][0]["content"] += (
            "\n\nEXTERNAL REVIEW by a local speaker (extra opinion; judge each point yourself). Accept an added word or phrase only if a finding source or well-known common knowledge "
            "supports it for this region and it obeys all rules above; reject points that break a rule (e.g. relay sentences) or that you can show are wrong, and say so in changes. "
            "Old-data items that the reviewer dislikes stay unless a source contradicts them:\n" + external)
    extra = ("\n\nYOUR PREVIOUS DRAFT:\n%s\n\nLOCAL CHECK ISSUES:\n%s\n\nREVIEWER (verdict, items):\n%s\n\n"
             "Fix: reviewer items with severity major, every item with regression=true, every local check issue, AND every valid major/required fix or concrete rewrite in the EXTERNAL REVIEW (even if the S3 reviewer reported 0 major items). Ignore minor items from S3. "
             "Obey all rules above (keep old content; habits within the length limits; "
             "no bare particles as phrases; phrases are short standalone responses, never relay or action sentences like 'I will pass it on to the owner'; phrases consistent with talk_style/habits; "
             "lexicon.use only locally characteristic words (no generic words such as 而已, 我们); avoid list without vague or forbidden words; 0-3 phrases per cell, empty when nothing is natural). "
             "Systematic checklist across all fields: "
             "(a) NEVER put greetings (Hello/Allô/もしもし/여보세요/مرحبا/Marhaba), farewells/hang-ups (Yalla bye/응, 끊어/또 통화해요/Thank you for calling), rally cries (Add oil/Fighting), caller-interrogation lines, or you're-welcome replies (De nada/Figurati/Graag gedaan/Gern) in phrases; "
             "(b) NEVER smuggle relay/note-taking/promising sentences into habits or lexicon.use; "
             "(c) NEVER use slash gender forms (ครับ/ค่ะ, anh/chị, عايز/عايزة) in spoken fields or lock gendered verbs/titles to one gender (specify matching speaker/caller gender in habits and keep phrases gender-neutral); "
             "(d) in lexicon.use/avoid, never combine two words with a slash (組屋／HDB) or append English parenthetical explanations; "
             "(e) Chinese phrases must contain ZERO Latin letters (no OK/noted/lah); "
             "(f) NEVER include Arabic dialect accent labels (Egyptian/Masri/Maghrebi/Darija/Gulf/Khaleeji/Levantine) or 'European Portuguese'/'European PT'/'Swiss German'. "
             "Keep everything else unchanged. Return the full corrected entry as JSON."
             % (json.dumps(draft, ensure_ascii=False), json.dumps(check.get("issues", []), ensure_ascii=False),
                json.dumps(review, ensure_ascii=False)))
    base["messages"][0]["content"] += extra
    base["model"] = S4_MODEL
    return base
