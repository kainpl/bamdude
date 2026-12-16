# Process-settings data of each slicer

The Slice dialog's settings panel shows the process tab of the slicer that
slices. Each slicer has a folder of its own, read from that slicer's own C++
sources at the release the slicer-api sidecar runs, never from the other
slicer: the two name, bound, group and translate their options differently.

| Folder | Slicer | Release (tag, commit) |
|---|---|---|
| `bambu_studio/` | Bambu Studio | `v02.09.02.65`, `7aff212e8ab491fb29065973e65de5e5fe0918b8` |
| `orcaslicer/` | OrcaSlicer | `v2.5.4`, `74449c731fb5ebcbb13dd950aa2016feef83a76c` |

Each holds:

- `process-schema.json` – every option the tab shows or a rule reads: type,
  mode, label, tooltip, unit, bounds, choices, default (`PrintConfig.cpp`).
- `process-ui-tree.json` – the slicer's own process tab: pages, groups, options
  in order (`TabPrint::build` in `Tab.cpp`), the process preset's options only
  (`s_Preset_print_options` in `Preset.cpp`) and none of the developer mode.
- `process-toggle-rules.json` – when the slicer greys out an option
  (`toggle_field`) or hides it (`"hide": true`, `toggle_line`), read from
  `toggle_print_fff_options` in `ConfigManipulation.cpp` as the slicer runs it:
  a later toggle of an option wins, `if`/`else` and loops are kept, enumerators
  are written as the values the slicer serialises them to, and the slicer's own
  helpers are expanded. BamDude slices for Bambu Lab printers only and the panel
  edits the process preset, so `is_BBL_Printer` and `is_global_config` are true.
- `process-uk.json` – the Ukrainian text of the tab, display only.
- `process-uk-overrides.json` – reviewed supplements to it (below).

Keys, enum values, defaults and bounds stay in the slicer's own form; what a
slice is sent is serialised through the same slicer's schema.

## Regenerate

Development only, from the repository root. Bump both pins here and in
`scripts/sync_slicer_translations.py` with the sidecar (`slicer-api/.env`,
`BAMBU_VERSION` / `ORCA_VERSION`).

```sh
# The slicer's sources at its release, byte for byte (no line-ending conversion):
git -C <BambuStudio clone> -c core.autocrlf=false -c core.eol=lf archive v02.09.02.65 \
    src/libslic3r src/slic3r/GUI/Tab.cpp src/slic3r/GUI/ConfigManipulation.cpp bbl/i18n/uk \
    | tar -x -C <dir>
python scripts/extract_slicer_process_schema.py --source <dir> --out frontend/src/data/slicer/bambu_studio

python -m pip install polib==1.2.0
python scripts/sync_slicer_translations.py --slicer bambu_studio --catalog <dir>/bbl/i18n/uk/BambuStudio_uk.po
python scripts/sync_slicer_translations.py --slicer bambu_studio --catalog <dir>/bbl/i18n/uk/BambuStudio_uk.po --check
```

OrcaSlicer is the same with tag `v2.5.4`, `localization/i18n/uk` in the archive,
`--out frontend/src/data/slicer/orcaslicer` and `--slicer orcaslicer --catalog
<dir>/localization/i18n/uk/OrcaSlicer_uk.po`. Without `--catalog` the sync script
downloads the pinned catalogue and checks its SHA-256.

The extractor prints what it could not read (a default, a bound, a key the tab
names that no definition has) for review. The sync script uses polib, never a
parser of its own; it ignores fuzzy, obsolete, plural and contextual entries,
matches only text equal but for whitespace, and fails on a string of the tab
without a translation or on a supplement nothing uses.

## Translations

Each slicer's Ukrainian is its own pinned gettext catalogue, by that slicer's
Ukrainian translation contributors (Bambu Studio's "BambuLab Україна";
OrcaSlicer's credited translator Andrij Mizyk), reused under the slicers'
AGPL-3.0 licence, the licence of BamDude:

| Slicer | Catalogue | SHA-256 |
|---|---|---|
| Bambu Studio | `bbl/i18n/uk/BambuStudio_uk.po` | `867ba09d0df5148b134067e5146e7a032dbc0bb5551f514df2df825578a5949b` |
| OrcaSlicer | `localization/i18n/uk/OrcaSlicer_uk.po` | `9b36e4d700fc0bc8559b3653a9373c0e028038b1a46c50dab0ceaf4b49116468` |

Neither slicer borrows the other's catalogue: their words differ (Bambu Studio's
sparse infill is «Розріджене», OrcaSlicer's «Часткове»; Bambu Studio's prime
tower is a «Підставка для очищення форсунки», OrcaSlicer's a «Підготовча
вежа»), and a panel in one slicer's words must read as that slicer does.

`process-uk-overrides.json` holds reviewed supplements, each keyed by the whole
English text so a schema update cannot reuse a translation describing other
behaviour:

- text the catalogue has no entry for – written in that slicer's own words
  (Bambu Studio's: «Розріджене», «Підставка для очищення форсунки», «раммінг»),
  proper names as OrcaSlicer's catalogue gives them (Перлін, Вороного), the
  apostrophe ʼ and the quotes «»;
- an entry of the catalogue that is plainly wrong: a typo («Кібічний»), English
  left as the translation, or a meaning the English does not have (Bambu
  Studio's «Дозвіл нарізки» for Resolution, «нитка розжарення» for filament,
  «Порівняння з підтримкою» for flushing into support; OrcaSlicer's second
  lateral lattice angle labelled as the first). The catalogue's style is left
  as the slicer ships it.

Review numbers, limits and conditions with special care.

The panel loads a catalogue only when Ukrainian is chosen; a slow or failed one
never holds up the form, which falls back to the slicer's English. Search
accepts the translated text and the English keys; a language change keeps the
values edited; printer and user preset names are never translated.
