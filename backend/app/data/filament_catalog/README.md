# Filament identity catalog (system tier)

`bambu.json` and `orca.json` are **generated** distillates of the Bambu-printer
filament profiles from the two slicer reference checkouts: the BBL vendor
bundle, and in OrcaSlicer ≥ 2.5 also the BBL presets of `OrcaFilamentLibrary`
(`filament/<Brand>/BBL/`), merged through the library's own bases (the bundle
wins a name both hold). They are the SYSTEM
tier of the filament family catalog (spec:
`docs/superpowers/specs/2026-08-22-filament-family-catalog-design.md`):
identity only — family (`filament_id` ↔ alias ↔ vendor ↔ type) and preset
(name ↔ versioned `setting_id` ↔ family ↔ temps ↔ compatible printers). Preset
*content* for slicing is deliberately NOT here; it stays with the slicer
sidecar / clouds / local presets.

Loaded by `backend/app/utils/filament_catalog.py`. The user's DB never holds
these rows — the user tier lives in `user_filament_presets` /
`user_filament_families` (m149).

## Regenerating (part of the BS / Orca Reference Sync protocol)

```bash
python scripts/distill_filament_catalog.py <BambuStudio checkout> --tag <tag>   # -> bambu.json
python scripts/distill_filament_catalog.py <OrcaSlicer checkout> --tag <tag>    # -> orca.json + orca_filament_ids.json
```

Then `git diff` this folder — output is deterministic (sorted rows), so the
diff shows exactly what upstream changed. **Never hand-edit the JSONs.**

Current sources:

| File | Source | Tag |
|---|---|---|
| `bambu.json` | BambuStudio | v02.09.02.62 |
| `orca.json` | OrcaSlicer | v2.5.4 |
| `orca_filament_ids.json` | OrcaSlicer | v2.5.4 |

`bambu.json` was checked against v02.09.02.65 on 2026-12-18: the BBL profiles
did not change, so the file stays as distilled.

### OrcaSlicer's own filament ids (`orca_filament_ids.json`)

OrcaSlicer ≥ 2.5 gives every BBL filament an id of its own (`OF…`) and
translates to Bambu's only at the printer boundary, from its
`resources/printers/bambu_filament_ids.json`. A printer resolves Bambu's ids
only, so the distiller translates too: whenever the checkout carries that table,
the catalog it writes holds Bambu ids, and the table is written here for the one
runtime translator (`utils/filament_catalog.bambu_filament_id`) — an Orca Cloud
profile carries `OF…` ids whatever our catalog was distilled from.

```bash
python scripts/distill_filament_catalog.py <OrcaSlicer checkout> --ids-only   # only the id table
```

An Orca id the table lacks is "no id" (the profile's `inherits` is followed),
never a family.

## Reading the distiller's error report

Lines like `unresolvable leaf (filament_id=None ...)` name presets of the BBL
bundle whose inherits chain never reaches a `filament_id` (in OrcaSlicer v2.4.2
several community families had no `@base` at all). Such presets cannot be
assigned to an AMS tray by id, so excluding them from the identity catalog is
correct behaviour, not a distiller failure. Both slicers distill with 0 errors
today.

The summary line also counts the library presets left out: OrcaSlicer 2.5 moved
the third-party BBL filaments Bambu Studio does not ship (BETA, Polymaker's
Panchroma, COEX, Overture, addnorth, …) into `OrcaFilamentLibrary` with Orca ids
of their own. Only the ones its table maps to a Bambu id are read (one preset at
v2.5.4); the rest carry an id no printer knows, so they and their family are not
in the catalog (an untranslatable Orca id is "no id", never a family). v2.5.4
leaves out 749 such presets; v2.4.2's catalog had 82 of these families under
older ids (`BABB00` …) that Orca 2.5 no longer uses.
