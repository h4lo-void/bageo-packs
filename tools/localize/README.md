# tools/localize

Pipeline that drafts the regional speech data (`habits`, `talk_style`, `phrases`, `lexicon`) for `bageo-packs` with the Claude API.
Steps: S0 coverage list -> S1 research with web search -> S2 write entry -> local literal check -> S3 review -> S4 fix (max 3 rounds, then hold).

## Setup

- Python 3.9+, standard library only. `check_lit.py` also needs `opencc-python-reimplemented` (put it on `PYTHONPATH`, for example `pip install --target deps opencc-python-reimplemented`).
- Work folder (`LOCALIZE_WORK`, default: current folder) holds `key` (the API key, one line, `chmod 600`; never printed or logged), `ref/data.rs` (copy of `crates/packs/src/data.rs` from bageo-call), `bageo-packs/` (this repo; or set `PACKS_DIR`).
- `LOCALIZE_CREDIT_LEFT` (US$) is the credit you have left; the ledger guard refuses to send when spent + in flight + this request's worst case > credit left - 10.
- Run from the work folder with `PYTHONPATH=deps:tools/localize`.

## Run

```sh
# a work dir has manifest.json: {"units":[{"id","region","lang","kind":"region|multilang"}]}
python3 tools/localize/run_batch.py --step s0 --out .                       # coverage list (coverage.json, SUMMARY.md)
python3 tools/localize/run_batch.py --step s1 --dir DIR --only id1,id2      # research, Batch (add --sync for single requests)
python3 tools/localize/run_batch.py --step s1 --dir DIR --collect           # fetch finished batches
python3 tools/localize/auto.py --dir DIR --batch                            # S2 -> check -> S3 -> S4 ..., one move per call; rerun until done
python3 tools/localize/auto.py --dir DIR --sync                             # same, single requests, runs to the end
python3 tools/localize/report.py DIR                                        # costs and verdicts
```

- `auto.py` keeps state in `DIR/auto.json` (`pass` / `hold` / phase per unit). Pass = no major review item, no regression, local check clean; minor items are only logged.
- Drafts: `DIR/drafts/<id>.json` (older rounds `.vN.json`), review `DIR/review/`, local check `DIR/check/`, research `DIR/findings/`. Optional outside opinions go to `DIR/external/<id>.md` and are given to S4.
- Spend is appended to `spend.csv`; every request is reserved in `ledger.jsonl` (reserved -> submitted -> settled/released) before it is sent.
- Prices are in `common.py` (`PRICES`); check them before a big run.

## Notes

- S2/S3/S4 use `output_config.format` JSON Schema (forced tool use is rejected by these models). The reply is validated locally.
- Phrases are short standalone responses only (0-3 per who x level); relay, note-taking and courtesy sentences are rejected by the rules and the checker.
- The checker is literal only (lengths, bare particles, script, dialect characters, banned words, duplicates). Meaning is judged by S3.
