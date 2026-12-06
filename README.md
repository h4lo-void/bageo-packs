# bageo-packs

The public library of local data for [Bageo](https://github.com/h4lo-void/bageo-call): regional phone manners, multi-language translations, regional scam patterns, voice pack prompts and mascot artwork. Bageo itself ships only its core nine languages and built-in basics; everything beyond the core lives here so installers stay small and anyone can improve local content.

Every file starts as an AI draft (`draft` / `ai_checked`) until people who live there review and mark it `local_reviewed`. If you live in a region or speak a language, your review is the most valuable contribution.

Also in `README.zh-TW.md` (繁體中文).

## What is inside

- `regions/<code>.json`: one file per region (92 regions). Countries, primary language, parcel rules, number/time readback, common scams, local words, five talk styles for owner and assistant, and local details for stalling a scam caller.
- `places/<code>.json`: what shops, clinics and other businesses in a region usually ask on the phone, for AI errands (89 regions).
- `regions_multilang.json`: second-language versions of a region's greeting, habits and talk styles (21 combinations).
- `languages/<code>/`: one folder per extra language (62 languages + shared call layers). `call.json`, `names.json`, `notify.json`, `desktop.json`, `console.json`, and `_review.json` (Android APK translations are built directly into the APK in `bageo-call`).
- `art/<region>.json`: SVG mascot drawings for the 64 non-built-in regions, downloaded on demand by the console once a region is reviewed.
- `scams/`: isolated country phone-scam intelligence (`country_scams.json` and `countries/<iso>.json` for 205 countries) plus extra-language scam keywords and own-matter phrases (`keywords.json`).
- `voices/`: regional voice pack lines (`lines.json`) and release voice-pack manifest (`bageo-voices-index.json`).
- `prompts/<language>.json`: reworded prompt texts, the words Bageo tells the AI during a call. Only the texts that should differ from the ones built into Bageo; see [prompts/README.md](prompts/README.md).
- `research/<date>/`: research data that Bageo does not read yet. See the README in that folder.
- `source/`: English source strings, notes and `glossary.json`. Do not edit source text here (update in `bageo-call` first).
- `templates/`: templates for adding or editing a region or language.

## Help in three steps

1. Open the file for your region or language on GitHub (for example `regions/tw.json` or `languages/it/notify.json`), click edit, and fix what is wrong. To add a region, copy `templates/region.json`.
2. Open a Pull Request. Automated checks run cleanly and report any schema or translation rules in plain words.
3. Tick the checklist boxes in the Pull Request form (CC0 license and local reviewer confirmation). Maintainers review before merging.

See [CONTRIBUTING.md](CONTRIBUTING.md) for details.

## How Bageo uses it

Bageo bundles the core built-in baseline and fetches updates or on-demand extras (`lang-<code>.json.gz`, `art-<region>.json`, voices) from GitHub Releases here only when configured or requested in the console. Downloaded data is re-checked locally with the same validation rules before use.

Maintainers publish a release by pushing a tag named `vYYYYMMDDNN` (for example `v2026112101`), which validates all sources and builds all packs and indexes as release assets.

Each index is signed twice: `<index>.sig` for older Bageo versions, and `<index>.sig2`, which also signs the release number (the tag) and an expiry 90 days later. Newer Bageo versions use an index only before it expires and never one numbered lower than one they have used; the workflow refuses to sign a tag lower than the latest release. When `keys/` holds `bageo-keys.json` and its `.sig` (signed with both offline backup keys), every release carries them.

Release rules:

1. When the checker changes in `bageo-call`, merge it there first; then point `tools/bageo-call.ref` at the merge commit and merge here only after the Check passes again.
2. Ask the owner before pushing a tag. After the release, check that each index has both `.sig` and `.sig2`.
3. A Bageo version that reads `.sig2` is tagged only after a release here has `.sig2`, its two backup public keys are built in, and this repository's release has every new text it shows.
4. Publish a release at least every 90 days (better every two months): newer Bageo versions stop using an expired index.
5. After a key list revokes a key, the next Bageo version adds that key to `REVOKED_KEYS`.

## License

Data, artwork and translations: [CC0-1.0](LICENSE) (Public domain).

Workflows and scripts (`.github/` and `tools/`): Apache-2.0, see [LICENSE-scripts](LICENSE-scripts).
