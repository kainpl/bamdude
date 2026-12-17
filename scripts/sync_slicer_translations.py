"""Extract the panel's Ukrainian strings from each slicer's pinned gettext catalog.

Development only: pip install polib==1.2.0
Run from any directory. ``--slicer`` picks one slicer (default: every one), ``--kind``
one tab (``process`` or ``filament``; default: both); ``--catalog`` regenerates one
slicer offline from a local copy of its catalog, ``--check`` verifies the committed
output instead of writing it.

Each slicer's catalog is pinned to the release its panel data was extracted from
(``scripts/extract_slicer_process_schema.py``, ``scripts/extract_slicer_filament_schema.py``),
by commit and SHA-256. A tab's strings go to ``<kind>-uk.json``, its reviewed supplements
for what the catalog lacks are ``<kind>-uk-overrides.json``.

Interface text takes the en dash, never the em dash, so a catalogue's em dash
is written as an en dash.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import urllib.request
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import polib

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "frontend/src/data/slicer"


@dataclass(frozen=True)
class Catalog:
    name: str
    repo: str
    tag: str
    commit: str
    path: str
    sha256: str

    @property
    def url(self) -> str:
        return f"https://raw.githubusercontent.com/{self.repo}/{self.commit}/{self.path}"


KINDS = ("process", "filament")

CATALOGS = {
    "orcaslicer": Catalog(
        name="OrcaSlicer",
        repo="OrcaSlicer/OrcaSlicer",
        tag="v2.5.4",
        commit="74449c731fb5ebcbb13dd950aa2016feef83a76c",
        path="localization/i18n/uk/OrcaSlicer_uk.po",
        sha256="9b36e4d700fc0bc8559b3653a9373c0e028038b1a46c50dab0ceaf4b49116468",
    ),
    "bambu_studio": Catalog(
        name="Bambu Studio",
        repo="bambulab/BambuStudio",
        tag="v02.09.02.65",
        commit="7aff212e8ab491fb29065973e65de5e5fe0918b8",
        path="bbl/i18n/uk/BambuStudio_uk.po",
        sha256="867ba09d0df5148b134067e5146e7a032dbc0bb5551f514df2df825578a5949b",
    ),
}


def panel_strings(folder: Path, kind: str = "process") -> set[str]:
    """Every text the panel shows for one slicer's tab: its pages, groups and options' labels, tooltips, side texts,
    choices; for the Filament tab also its lines (label, tooltip, the label or unit a line gives an option) and the
    titles a group takes by the printer.

    Only the tree's options are shown; the schema's other options are there for the rules to read.
    """
    schema = json.loads((folder / f"{kind}-schema.json").read_text(encoding="utf-8"))
    tree = json.loads((folder / f"{kind}-ui-tree.json").read_text(encoding="utf-8"))
    texts: list[str | None] = []
    for page in tree:
        texts.append(page["page"])
        for group in page["groups"]:
            texts.append(group["group"])
            for key in group["options"]:
                option = schema[key]
                texts.extend(option.get(field) for field in ("label", "tooltip", "sidetext"))
                texts.extend(option.get("enum_labels", []))
            for line in group.get("lines", []):
                texts.extend([line["label"], line.get("tooltip")])
                texts.extend(line.get("labels", {}).values())
                texts.extend(line.get("sidetexts", {}).values())
    if kind == "filament":
        rules = json.loads((folder / "filament-toggle-rules.json").read_text(encoding="utf-8"))
        texts.extend(entry["title"] for entries in rules["titles"].values() for entry in entries)
    return {text for text in texts if text and text.strip()}


def sync(slicer: str, catalog_file: Path | None, check: bool, kinds: tuple[str, ...] = KINDS) -> None:
    pin = CATALOGS[slicer]
    if catalog_file:
        raw = catalog_file.read_bytes()
    else:
        with urllib.request.urlopen(pin.url, timeout=60) as response:
            raw = response.read()
    if hashlib.sha256(raw).hexdigest() != pin.sha256:
        raise SystemExit(f"{pin.name} catalog checksum differs; review the source pin first")
    # Use gettext's established parser. Fuzzy, obsolete, plural and contextual
    # entries are not authority for the context-free labels in our schema.
    catalog = {
        entry.msgid: entry.msgstr
        for entry in polib.pofile(raw.decode("utf-8")).translated_entries()
        if not entry.msgctxt and not entry.msgid_plural
    }
    folder = DATA / slicer
    for kind in kinds:
        _write(pin, catalog, folder, kind, check)


def _write(pin: Catalog, catalog: dict[str, str], folder: Path, kind: str, check: bool) -> None:
    strings = panel_strings(folder, kind)

    # The catalog may wrap a text differently from the source the schema was read
    # from. Match only the same words, never a similar tooltip whose numerical
    # advice may have changed.
    def source_words(text: str) -> str:
        return " ".join(text.replace("%%", "%").split())

    by_words = defaultdict(set)
    for source, target in catalog.items():
        by_words[source_words(source)].add(target)
    supplements = json.loads((folder / f"{kind}-uk-overrides.json").read_text(encoding="utf-8"))
    unused = set(supplements) - strings
    if unused:
        raise SystemExit(f"{pin.name} {kind}: remove or review {len(unused)} obsolete supplemental translations")
    result, missing = {}, []
    for source in sorted(strings):
        target = supplements.get(source) or catalog.get(source)
        if not target:
            candidates = by_words.get(source_words(source), set())
            if len(candidates) == 1:
                target = next(iter(candidates))
        if not target and re.fullmatch(r"[\d.,%\s-]+", source):
            target = source
        if not target and re.fullmatch(r"\d+ mm", source):
            target = source.removesuffix("mm") + catalog["mm"]
        if not target:
            missing.append(source)
        else:
            result[source] = target.replace("\u2014", "\u2013")
    if missing:
        raise SystemExit(f"{pin.name} {kind}: missing translations:\n" + "\n---\n".join(missing))
    text = json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    output = folder / f"{kind}-uk.json"
    if check:
        if not output.exists() or output.read_text(encoding="utf-8") != text:
            raise SystemExit(f"{output.relative_to(ROOT)} needs regeneration")
    else:
        output.write_text(text, encoding="utf-8", newline="\n")
    print(
        f"{pin.name} {kind}: {len(result)} Ukrainian strings; {len(supplements)} reviewed supplements; "
        f"{pin.tag} {pin.commit}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--slicer", choices=sorted(CATALOGS), action="append")
    parser.add_argument("--catalog", type=Path, help="a local copy of the one --slicer's catalog")
    parser.add_argument("--kind", choices=KINDS, action="append")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    slicers = args.slicer or sorted(CATALOGS)
    if args.catalog and len(slicers) != 1:
        parser.error("--catalog needs exactly one --slicer")
    for slicer in slicers:
        sync(slicer, args.catalog, args.check, tuple(args.kind or KINDS))


if __name__ == "__main__":
    main()
