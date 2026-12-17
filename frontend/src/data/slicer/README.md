# Process and filament settings data of each slicer

The Slice dialog's settings panel shows the process tab of the slicer that
slices, and its Filament tab for each slot's filament (`filament-*`, below). Each slicer has a folder of its own, read from that slicer's own C++
sources at the release the slicer-api sidecar runs, never from the other
slicer: the two name, bound, group and translate their options differently.

| Folder | Slicer | Release (tag, commit) |
|---|---|---|
| `bambu_studio/` | Bambu Studio | `v02.09.02.65`, `7aff212e8ab491fb29065973e65de5e5fe0918b8` |
| `orcaslicer/` | OrcaSlicer | `v2.5.4`, `74449c731fb5ebcbb13dd950aa2016feef83a76c` |

Each holds:

- `process-schema.json` – every option a process preset holds
  (`s_Preset_print_options` in `Preset.cpp`), so a file's own settings are
  judged as the panel's are: type, mode, label, tooltip, unit, bounds, choices,
  default (`PrintConfig.cpp`), and `validate_min` – a lower bound the slicer's
  `validate` holds the option to besides its range (a layer height or bridge
  flow of 0, a negative skirt height), `exclusive` when the bound itself is
  refused.
- `process-ui-tree.json` – the slicer's own process tab: pages, groups, options
  in order (`TabPrint::build` in `Tab.cpp`, a line added by its key or through
  an `Option` object alike), the process preset's options only
  (`s_Preset_print_options` in `Preset.cpp`) and none of the developer mode.
  An option the panel does not offer is left out by name, with its reason
  (`LEFT_OUT` in the extractor): what names a program or plugin to run (the
  server refuses those keys too, from the panel and from a file's own
  settings; the extractor stops on an option with a plugin type the server's
  `REFUSED_KEYS` does not name), the exported file's name, and text of many
  lines the panel's one-line field cannot hold. The plugin guard reads the
  way `PrintConfig.cpp` marks an option today – `def->plugin_type` or a
  `GUIType::plugin_*` on the option's own `def`, a literal name or one built
  in a loop; an option marked another way (through a helper, another
  pointer, another file) or a program option with no plugin mark, as
  `post_process` is, passes it, and is refused only because `REFUSED_KEYS`
  names it by hand.
- `process-toggle-rules.json` – when the slicer greys out an option
  (`toggle_field`) or hides it (`"hide": true`, `toggle_line`), read from
  `toggle_print_fff_options` in `ConfigManipulation.cpp` as the slicer runs it:
  a later toggle of an option wins, `if`/`else` and loops are kept, enumerators
  are written as the values the slicer serialises them to, and the slicer's own
  helpers are expanded. A local the source assigns again is a new local from
  there on; assigned under an `if`, it is `{"if", "then", "else"}` – the new
  value while the condition holds, the old one when it does not, and unknown
  when the condition is, unless both agree. `choices` lists the fields whose
  choices the tab narrows by another setting (`TabPrint::toggle_options`:
  Support style offers the tree styles for tree supports, grid and snug for
  normal ones; OrcaSlicer offers no Cone wipe tower wall on a Bambu Lab
  printer, and «Leading edge only» brims only on a belt printer); the panel
  offers only those, and keeps a value already set. Every narrowing statement
  (a list picked, a choice skipped) is read whole or printed: a field's block is
  read only when it holds exactly one, a flag assigned again after its
  declaration is printed, so is a narrowing before the first field, and a field
  is found by `get_field("x"` whatever follows it. `validate` lists what the
  slicer's `validate` refuses of a combination: an option that refuses others'
  values when on (the spiral vase: one wall, no infill, no top shells, no
  supports), a 100 % density with a pattern the top surface does not take (Bambu
  Studio; `fix` is the pattern its tab switches to), and the line widths – at
  most a number of times the largest nozzle, OrcaSlicer's bridge the smallest, a
  percent of the largest where the check reads one so. A check is read only when
  it refuses by its own condition alone: `validate` does nothing to its messages
  but add one, read them and return them (after an `erase`, a `clear`, an
  assignment or a subscript of them no check is read); its `if` starts a
  statement of `validate` itself (or of a plain block in it) or is an `else if`
  after links that do nothing but refuse; no exit comes before it (a `return`,
  `throw` or `goto`, or a call whose name holds `throw`, `exit`, `abort` or
  `terminate`); its chain ends in no plain `else`; and it governs nothing but
  its own refusal. Any other shape – in a loop, a `switch`, a `try`, a lambda,
  another check or a plain `else` – is printed, not read. The line widths are
  read only as a block of `validate` itself before its first exit; the range
  loop and the widths only while they name no other process option. Every other
  check of a process option in `validate` is printed – each option it names
  outside the messages it adds (a member of `cfg` or of any other name, or
  quoted) – and one that can never hold (the layer height's `fmod` by a factor
  below its threshold) refuses nothing. What `Print::validate` refuses of each
  object that the process and the printer decide alone is listed too: a layer
  above the nozzle (`layer_nozzle`), a line no wider than the layer or wider
  than a number of times the nozzle (`object_line_width`, the support's only
  with support or a raft, OrcaSlicer's locked zag lines only with that pattern),
  OrcaSlicer's bridge narrower than the layer while thick bridges are not both
  on (`bridge_layer`) and its organic tree's tip and branch against the support
  line (`organic_tree`). The nozzle is Bambu Studio's process preset nozzle
  (`primary`: `printer_variant`, else the first) or one the print uses (`used`):
  which ones depends on the model's filaments, so the panel holds such a check
  against the nozzle that refuses least. What needs the model (several objects
  in spiral vase mode, the prime tower, the build volume) is the slicer's to
  judge; every other refusal of `Print::validate` that names a process option is
  printed – named in its words or in anything it runs under (an `if` or an
  `else`'s `if` around it, the header of a loop or `switch` that holds it, the
  `if` of a skip before it), through any configuration (an object's, a region's,
  the defaults, a name given to one or declared of a configuration's type) or
  through a local, by each write of it (an assignment, through a pointer too,
  `++` / `--`, a member call that changes it, `<<` at a statement's start, a
  declaration of a type of one name that `unsigned`, `signed`, `long` or `short`
  may precede) and what that write runs under – read after the write, and before
  it in a loop that holds both when the local is declared outside the loop's
  body; a `for` or `if` header's local, or a lambda's parameter given a default,
  is another local, seen only there; a local written another way (passed by
  reference to a function, say) is not followed. A check under an `else` or a
  `switch`; after a `continue` or `break` of a loop that holds it, or after a
  `return` of no refusal (nothing, or an empty message – `std::string()`, `""`,
  `{}` – alone or before further fields, braced or in
  `StringObjectException(…)`; but the one taken when there are no objects); or –
  the layer heights and the bridge, which carry no condition – under any `if`,
  runs under a condition not read and is not read. A statement ends by its kind;
  one no keyword heads, at its first `;` that no bracket holds, outside string
  and character literals (a character literal of one character or more, a string
  to its next unescaped quote; a digit separator opens none).
- `process-uk.json` – the Ukrainian text of the tab, display only.
- `process-uk-overrides.json` – reviewed supplements to it (below).

The Filament tab (`scripts/extract_slicer_filament_schema.py`, which reads C++
as the process extractor does):

- `filament-schema.json` – every option a filament preset holds
  (`s_Preset_filament_options`) or the tab names, in the process schema's form;
  an override option `PrintConfigDef` declares in a loop over a list of keys
  (`filament_extruder_override_keys`) is the printer option its key names
  without `filament_`, copied as the loop copies it. `nullable` marks an option
  the tab offers with an «override» check box: unticked, the printer's value
  holds (the server takes `nil` for these keys only, `NULLABLE_KEYS`);
  `read_only` marks one the tab shows and the server never takes
  (`READ_ONLY_KEYS`: the type, the vendor, Bambu Studio's impact strength). The
  extractor stops when the tab's check boxes or the options it always greys out
  name a key the server's sets do not.
- `filament-ui-tree.json` – the tab's pages, groups and options in order
  (`TabFilament::build`, the groups its lambdas build included). A line of
  several options, or one with a label of its own, is a `lines` entry of its
  group: its label and tooltip, and the label or unit it gives one of its
  options (`labels`, `sidetexts`: Bambu Studio's «At» … «layers»). An option the
  tab adds only for some printers (`if (!m_single_hotend_change)`) gets a rule
  that hides it on the others. Left out by name, with the reason (`LEFT_OUT`):
  the start and end G-code and the notes (text of many lines), OrcaSlicer's
  plugin configuration, ramming table and adaptive pressure advance model, and
  the profile's dependencies (`compatible_*`).
- `filament-toggle-rules.json` – what the tab greys out or hides
  (`TabFilament::toggle_options`, the override page's
  `update_filament_overrides_page` inlined with its arguments), in the process
  rules' form for the same evaluator, a constant part folded. A printer or
  project fact the tab reads is a key of its own, `printer.<key>` or
  `project.<key>` (`facts`; `.size` is a vector's number of entries, `.max` its
  largest): the panel reads them from the printer profile the sidecar
  flattened and from the project, and leaves the field available while one is
  unknown. An override's check box greyed out greys its option out; an option
  following its own check box is the third state the panel draws. `titles`
  names a group by the printer (Bambu Studio's auxiliary fans by their side):
  the first entry whose `if` holds gives the title, an unknown condition the
  built one. A widget's state the panel has not (Bambu Studio's purge-mode
  switch) stays unknown, so both flush temperatures are offered.
- `filament-uk.json`, `filament-uk-overrides.json` – its Ukrainian text and
  supplements, as the process tab's.

`is_BBL_printer` is true here too; the tab's rules are read with it.

BamDude slices for Bambu Lab printers only and the panel edits the process
preset, so `is_BBL_Printer` and `is_global_config` are true. A printer fact
every Bambu Lab machine profile of the release shares is held at its value –
the G-code flavour is `marlin`, so the Klipper and Marlin 2 lines are hidden as
the slicer hides them; no printer is a belt printer (OrcaSlicer). The extractor
checks each against `resources/profiles/BBL/machine` and stops on a release
where one differs. What the panel cannot know stays unknown and leaves the
field available: other printer facts (`printer_type`, a hotend handled as an
extruder), the application's state and the project (the support gap a
multi-diameter project replaces).

Keys, enum values, defaults and bounds stay in the slicer's own form; what a
slice is sent is serialised through the same slicer's schema, and a value the
slicing slicer does not take is shown, said and never sent: an OrcaSlicer
choice under Bambu Studio, a percentage where it takes an amount, a number
outside the range its fields take or below its `validate_min` (its command
line refuses the whole slice for one; a list of amounts or percents, which no
`validate` loop checks, is held to the range as its field holds it), or a value
set under the other slicer that this one reads as something else
(`NAMED_ALIKE`: Bambu Studio's painted `brim_ears` and OrcaSlicer's mouse ears;
support walls 0 and an ironing inset of 0; `PERCENT_IN_ONE`: a seam gap or
wipe speed without `%`, a percentage in Bambu Studio and an amount in
OrcaSlicer). A file's own value is judged the same way, as written under the
slicer that wrote the file (`design_settings.file_slicer`: OrcaSlicer's own
marks, else the version form its `Application` and project settings carry –
OrcaSlicer 1.6–1.8 wrote Bambu Studio's and reads as it); one the two read
differently is not sent while the file names neither. A value of the panel or
the file in a combination `validate` or `Print::validate` refuses is held back
too, and the slice runs with the preset's; while the preset's own values are
not known, only a combination the panel's and the file's values make alone is
held back, and one that rests on the preset is said. Every shared choice labelled differently and every
shared number whose range or stated sentinel differs is judged in a test, so a
new release's difference fails until it is read.

## Regenerate

Development only, from the repository root. Bump both pins here and in
`scripts/sync_slicer_translations.py` with the sidecar (`slicer-api/.env`,
`BAMBU_VERSION` / `ORCA_VERSION`).

```sh
# The slicer's sources at its release, byte for byte (no line-ending conversion):
git -C <BambuStudio clone> -c core.autocrlf=false -c core.eol=lf archive v02.09.02.65 \
    src/libslic3r src/slic3r/GUI/Tab.cpp src/slic3r/GUI/ConfigManipulation.cpp \
    resources/profiles/BBL/machine bbl/i18n/uk | tar -x -C <dir>
python scripts/extract_slicer_process_schema.py --source <dir> --out frontend/src/data/slicer/bambu_studio

python -m pip install polib==1.2.0
python scripts/extract_slicer_filament_schema.py --source <dir> --out frontend/src/data/slicer/bambu_studio

python -m pip install polib==1.2.0
python scripts/sync_slicer_translations.py --slicer bambu_studio --catalog <dir>/bbl/i18n/uk/BambuStudio_uk.po
python scripts/sync_slicer_translations.py --slicer bambu_studio --catalog <dir>/bbl/i18n/uk/BambuStudio_uk.po --check
```

`--kind process` or `--kind filament` syncs one tab; without it, both.
`backend/tests/unit/test_slicer_filament_extractor.py` extracts the Filament tab
again from a `references/BambuStudio` or `references/OrcaSlicer` checkout beside
the repository, when there is one, and compares it with the committed files.

OrcaSlicer is the same with tag `v2.5.4`, `localization/i18n/uk` in the archive,
`--out frontend/src/data/slicer/orcaslicer` and `--slicer orcaslicer --catalog
<dir>/localization/i18n/uk/OrcaSlicer_uk.po`. Without `--catalog` the sync script
downloads the pinned catalogue and checks its SHA-256.

The extractor prints what it could not read (a default, a bound, a key the tab
names that no definition has), what it left out and why, each local the source
assigns again and each held value it found assigned, for review. The sync script uses polib, never a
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

`process-uk-overrides.json` and `filament-uk-overrides.json` hold reviewed
supplements, each keyed by the whole
English text so a schema update cannot reuse a translation describing other
behaviour:

- text the catalogue has no entry for – written in that slicer's own words,
  as its catalogue says them most (Bambu Studio's: «Розріджене», «Підставка для
  очищення форсунки», «згладжування», «раммінг»),
  proper names as OrcaSlicer's catalogue gives them (Перлін, Вороного), the
  apostrophe ʼ and the quotes «»;
- an entry of the catalogue that is plainly wrong: a typo («Кібічний»), English
  left as the translation, or a meaning the English does not have (Bambu
  Studio's «Дозвіл нарізки» for Resolution, «нитка розжарення» for filament,
  «Порівняння з підтримкою» for flushing into support; OrcaSlicer's second
  lateral lattice angle labelled as the first; Bambu Studio's «основна башта»
  for the prime tower);
- an entry of the catalogue that names a control by other words than the panel
  shows it (two of Bambu Studio's tooltips send the reader to a «вежа для
  підготовки філаменту», which the panel calls «Підставка для очищення
  форсунки»). The catalogue's style is left as the slicer ships it,
  but for the em dash: interface text takes the en dash, so the sync script
  writes a catalogue's em dash as an en dash.

Review numbers, limits and conditions with special care.

The panel loads a catalogue only when Ukrainian is chosen; a slow or failed one
never holds up the form, which falls back to the slicer's English. Search
accepts the translated text and the English keys; a language change keeps the
values edited; printer and user preset names are never translated.
