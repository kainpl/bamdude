"""Import BambuStudio's HMS error descriptions into BamDude's data files.

BambuStudio ships ``resources/hms/hms_{lang}_{prefix}.json`` per model, where
``prefix`` is the first three characters of a printer's serial number. Each file
holds two sections, and they are keyed DIFFERENTLY:

* ``data.device_hms.{lang}[]``   — ``ecode`` is a **16-character** full code
* ``data.device_error.{lang}[]`` — ``ecode`` is an **8-character** short code

⚠️ **Both halves are needed.** BamDude's previous descriptions came from the
short-code half alone, which is why they intersected ``device_error`` in 692
places and ``device_hms`` in **zero** — while ``device_hms`` is the half that
printers actually report. A print that could not record its timelapse said so
with `0500010000030004`, and BamDude had no text for it, anywhere.

⚠️ **Per model, and deliberately not deduplicated.** 1 271 codes carry different
text on different machines — `0C00020000010001` is a horizontal laser on one and
a height-measuring laser on another — so a merged catalogue would confidently
describe the wrong mechanism. The redundancy is the price of being right, and it
is only ~4 MB.

⚠️ Deduplication belongs to the TRANSLATION pipeline, not to storage: the same
sentence repeats across up to seven models, so translating the distinct set is a
fifth of the work for an identical result. See ``translate_hms_catalogue.py``.

⚠️ **A refresh adds and updates, it never removes.** Studio replaces its packaged
file with Bambu's answer, and that answer carries far fewer codes (2 936 against
5 161 for one model in 2026-12): a printer on older firmware still reports the
retired ones, and a code with no text is a bare number to its operator. So a
catalogue is the packaged file, then what we ship, then the live answer on top.

⚠️ **A changed sentence loses its Ukrainian.** The old translation describes the
old sentence, so the code's ``uk/`` entry goes unless the new sentence is already
translated somewhere; ``translate_hms_catalogue.py --export`` then lists it.

Usage:
    python scripts/import_hms_catalogue.py [--bs-checkout PATH] [--offline]
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

# The models BambuStudio ships a catalogue file for, by serial-number prefix:
# the nine files under resources/hms of v02.09.02.62 (32X = H3C, 331 = P3C).
PACKAGED = ["093", "094", "20P", "22E", "239", "26A", "31B", "32X", "331"]

# ⚠️ Everything else Bambu serves, which BS fetches at runtime instead of
# shipping. `HMS.cpp` lists the types it loads from disk in
# `package_dev_id_types` — eight in v02.09.02.62 (093, 094, 239, 20P, 22E, 31B,
# 32X, 331: the A2L's 26A is shipped but not listed, so Studio asks the
# endpoint for it) — and for any other device type calls
# `query.php?lang=…&d=<type>`, so a P1S or an A1 mini has descriptions in
# Studio without a file on disk.
#
# Missing that half meant half the fleet had no descriptions at all: an A1 mini
# fault reached the operator as a bare "12FF_0001".
#
# ⚠️ Read off hms_actions.json rather than listed here. That file is Bambu's own
# enumeration of device types — there is no other published list, and BS itself
# only learns of a type by being handed one — so a refresh of the action
# catalogue brings any new machine's descriptions with it instead of waiting
# for someone to notice a hardcoded list is short.
HMS_QUERY_URL = "https://e.bambulab.com/query.php"
SECTIONS = ("device_hms", "device_error")

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CHECKOUT = REPO_ROOT / "temp" / "references" / "BambuStudio"
OUT_DIR = REPO_ROOT / "backend" / "app" / "data" / "hms"
UK_DIR = OUT_DIR / "uk"

ACTIONS_FILE = REPO_ROOT / "backend" / "app" / "data" / "hms_actions.json"


def known_device_types() -> list[str]:
    try:
        keys = set(json.loads(ACTIONS_FILE.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        keys = set()
    keys.discard("default")  # the model-independent bucket, not a device
    return sorted(keys | set(PACKAGED))


def build_catalogue(source: dict, lang: str) -> dict[str, str]:
    """Flatten one BambuStudio file into ``{ecode: description}``.

    Entries with no text are dropped: an empty description renders as a blank
    line where the "unrecognised code" fallback would otherwise have told the
    operator something useful.

    Tolerates a missing section, a missing language and a missing ``data`` key —
    not every prefix ships both halves, and asking for a language BS does not
    carry (``uk``, for one) must be empty rather than a crash.
    """
    data = source.get("data") or {}
    out: dict[str, str] = {}
    for section in SECTIONS:
        for entry in (data.get(section) or {}).get(lang) or []:
            ecode = (entry.get("ecode") or "").strip()
            intro = (entry.get("intro") or "").strip()
            if ecode and intro:
                out[ecode] = intro
    return out


def fetch_catalogue(device: str, lang: str) -> dict | None:
    """Ask Bambu for a device type's descriptions.

    Parity with `HMS.cpp`: it queries the same endpoint with the same two
    parameters, for a packaged type too -- the packaged file is its fallback. Returns
    None on any failure — a device we cannot describe is the state we were
    already in, and it must not fail the whole import.
    """
    import urllib.error
    import urllib.request

    url = f"{HMS_QUERY_URL}?lang={lang}&d={device}"
    # ⚠️ A User-Agent is not optional here: the endpoint answers curl and
    # returns 403 to urllib's default "Python-urllib/3.x". Same host our
    # action importer already talks to through requests, which sets one.
    request = urllib.request.Request(url, headers={"User-Agent": "BamDude-HMS-Import/1.0"})  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310 - fixed https host
            payload = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        print(f"  {device}: query failed ({exc})")
        return None
    if payload.get("result") != 0:
        print(f"  {device}: query returned result={payload.get('result')}")
        return None
    return payload


def merge_catalogue(packaged: dict[str, str], shipped: dict[str, str], live: dict[str, str]) -> dict[str, str]:
    """One model's refreshed catalogue: the live text wins, and no code we describe is lost."""
    return {**packaged, **shipped, **live}


def _same_sentence(text: str) -> str:
    """The key two spellings of one sentence share: Bambu's texts differ by a double space or a dash."""
    return re.sub(r"\s+", " ", text.replace("—", "–")).strip()


def known_translations(english: dict[str, dict[str, str]], ukrainian: dict[str, dict[str, str]]) -> dict[str, str]:
    """``{english sentence: ukrainian}`` of the catalogues as they stand together."""
    return {
        _same_sentence(text): ukrainian[device][code]
        for device, catalogue in english.items()
        for code, text in catalogue.items()
        if code in ukrainian.get(device, {})
    }


def carry_translations(catalogue: dict[str, str], known: dict[str, str]) -> dict[str, str]:
    """The Ukrainian of a refreshed catalogue: only sentences translated as they read now."""
    return {code: known[key] for code, text in catalogue.items() if (key := _same_sentence(text)) in known}


def _read(path: Path) -> dict[str, str]:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _write(path: Path, catalogue: dict[str, str]) -> None:
    path.write_text(
        json.dumps(catalogue, ensure_ascii=False, indent=0, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Import BambuStudio HMS descriptions")
    parser.add_argument("--bs-checkout", type=Path, default=DEFAULT_CHECKOUT)
    parser.add_argument(
        "--offline",
        action="store_true",
        help="do not ask Bambu: only add the codes the BS checkout has and we do not",
    )
    args = parser.parse_args()

    hms_dir = args.bs_checkout / "resources" / "hms"
    if not hms_dir.is_dir():
        raise SystemExit(f"No BambuStudio HMS resources at {hms_dir}")

    devices = known_device_types()
    shipped = {device: _read(OUT_DIR / f"{device}.json") for device in devices}
    ukrainian = {device: _read(UK_DIR / f"{device}.json") for device in devices}
    known = known_translations(shipped, ukrainian)
    total = untranslated = 0
    for device in devices:
        src = hms_dir / f"hms_en_{device}.json"
        packaged = build_catalogue(json.loads(src.read_text(encoding="utf-8")), "en") if src.exists() else {}
        answer = None if args.offline else fetch_catalogue(device, "en")
        live = build_catalogue(answer, "en") if answer else {}
        before = shipped[device]
        catalogue = merge_catalogue(packaged, before, live)
        if not catalogue:
            print(f"  {device}: nothing packaged, shipped or answered, skipped")
            continue
        _write(OUT_DIR / f"{device}.json", catalogue)
        translated = carry_translations(catalogue, known)
        if translated:
            _write(UK_DIR / f"{device}.json", translated)
        added = len(catalogue.keys() - before.keys())
        changed = sum(1 for code, text in before.items() if catalogue[code] != text)
        total += len(catalogue)
        untranslated += len(catalogue) - len(translated)
        source = f"live {answer.get('ver', '')}" if answer else "no live answer"
        print(f"  {device}: {len(catalogue):>5} entries, {added} new, {changed} changed ({source})")
    print(f"  total: {total} entries, {untranslated} without Ukrainian")


if __name__ == "__main__":
    main()
