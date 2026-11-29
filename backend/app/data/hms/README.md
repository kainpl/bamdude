# HMS error descriptions

Generated from BambuStudio by `scripts/import_hms_catalogue.py`. **Do not edit by
hand** — re-run the script instead.

- **Source:** BambuStudio `resources/hms/hms_en_{prefix}.json` @ tag `v02.09.02.62` for the
  nine prefixes it ships (`093, 094, 20P, 22E, 239, 26A, 31B, 32X` = H3C, `331` = P3C); the
  other seven (`00M, 00W, 01P, 01S, 030, 039, 03W`) from Bambu's `query.php`, as Studio fetches
  them. Studio's `package_dev_id_types` (`HMS.cpp`) lists eight of the nine — not the A2L's
  `26A`, which it asks the endpoint for.
- **One file per model prefix** — the first three characters of a serial number,
  the same key `hms_actions.json` uses.
- **63 148 entries across 16 models, ~7.8 MB.**

## Why per model, and not deduplicated

Only 8 410 of those codes are unique; the rest repeat across models. Merging them
would be smaller and **wrong**: **2 201 codes carry different text on different
machines**. `0C00020000010001` is "The horizontal laser is not lit" on one and
"The height measuring laser is not lit" on another — two mechanisms behind one
number. A shared entry would describe the wrong one with full confidence.

⚠️ Deduplication belongs to the translation pipeline, never to storage. The same
sentence appearing seven times costs disk; the same sentence *translated* seven
times costs five times the work for nothing. See `scripts/translate_hms_catalogue.py`.

## Two key shapes, both required

| BS section | key length | example |
|---|---|---|
| `device_hms` | **16** hex chars | `050002000002000B` |
| `device_error` | **8** hex chars | `0580409C` |

⚠️ This is the mistake this data replaced. BamDude's old hardcoded table came
from the short-code half only — it intersected `device_error` in 692 places and
`device_hms` in **zero**, while `device_hms` is the half printers report. A
printer refusing to record a timelapse because its card was full reported
`0500010000030004`, and BamDude had no text for it anywhere.

Both halves are imported into one flat map per model. Lookup tries the full code
first (lossless), then the short one — see `services/hms_catalogue.py`.

## Ukrainian

BambuStudio ships 16 languages and **`uk` is not among them**, so ours is
generated: `uk/{prefix}.json`, produced by `scripts/translate_hms_catalogue.py`.
A code with no translation falls back to English rather than to a blank.

## Buttons (`../hms_actions.json`)

The buttons of a fault, per prefix, come from Bambu's `hms/GetActionImage.php` — Studio's
own source: `HMSQuery` reads its shipped `hms_action_<prefix>.json` and replaces it with the
endpoint's answer at most daily. `scripts/update_hms_actions.py --device <prefix>` fetches one
prefix (`d=`) and merges only that device's rows; a shipped file is the fallback, and its
`device: "default"` rows never go under a prefix. Action ids Studio's `ActionButton` does not
know are dropped (Studio draws no button for them).

| Prefixes | Source |
|---|---|
| `26A`, `32X`, `331` | endpoint `d=<prefix>`, 2026-11-29 (versions `202611242219`, `202611242234`, `202611242243`) |
| the rest, `default` | the whole endpoint, as first built |

## Re-syncing

1. Export the newest Bambu Studio tag's HMS resources (a working tree may be on another
   tag): `git -C <BambuStudio> archive <tag> resources/hms | tar -x -C <dir>`.
2. `python scripts/import_hms_catalogue.py --bs-checkout <dir>` (`--offline` to leave the
   endpoint-fetched prefixes as they are).
3. `python scripts/translate_hms_catalogue.py --export` / `--import` for strings
   the refresh added. ⚠️ `--import` rewrites `uk/<prefix>.json` from the work file alone:
   seed the work file from the existing `uk/` pairs first, or the old translations are lost.
4. Update the tag above and record the sync in the Bambu Studio audit notes.
