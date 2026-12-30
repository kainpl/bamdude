# Filament identity catalog (system tier)

`bambu.json` and `orca.json` are **generated** distillates of the Bambu-printer
filament profiles from the two slicer reference checkouts: the BBL vendor
bundle, and in OrcaSlicer ≥ 2.5 also the BBL presets of `OrcaFilamentLibrary`
(`filament/<Brand>/BBL/`). A library preset inherits within the library (its
own `fdm_filament_*` bases; the bundle only for a name the library lacks), a
bundle profile within the bundle; the bundle wins a preset name or a family id
both hold. They are the SYSTEM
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

### Retired families

A family the file had and the slicer no longer ships is carried over by the
distiller, marked `"retired": true`, with its presets whose name and setting id
are still free. Spools, calibrations and printer slots may still name it, and
the startup backfill (`services/filament_family_backfill.py`) clears a spool's
family link the catalog cannot resolve — so a family never simply disappears.
A retired family resolves like any other; a search for a new pick leaves it out
(`search_families`; the family picker lists it once the installation's spools,
presets or calibrations name it; the built-in filament list names it, marked
`retired`). A family the slicer ships again is current again, and one that only
one of the two files retired is current.

Before writing anything, the distiller reads the file it is about to replace and
refuses one it cannot read or one of the other slicer (BambuStudio vs
OrcaSlicer, judged as the default `--out` is); `--fresh` writes without it
(nothing carried over, and the next start clears the spool links to what is
gone — only for a deliberate reset).

Current sources:

| File | Source | Tag |
|---|---|---|
| `bambu.json` | BambuStudio | v02.09.02.62 |
| `orca.json` | OrcaSlicer | v2.5.4 |
| `orca_filament_ids.json` | OrcaSlicer | v2.5.4 |

`bambu.json` was checked against v02.09.02.65 on 2026-12-18: the BBL profiles
did not change, so the file stays as distilled. `orca.json` and
`orca_filament_ids.json` distilled from v2.5.5 on 2026-12-29 came out the same,
so they stay too.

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

The summary line also counts the library presets left out and the retired
families carried over. OrcaSlicer 2.5 moved the third-party BBL filaments Bambu
Studio does not ship (BETA, Polymaker's Panchroma, COEX, Overture, addnorth, …)
into `OrcaFilamentLibrary` with Orca ids of their own. Only the ones its table
maps to a Bambu id are read (one preset at v2.5.4); the rest carry an id no
printer knows, so they are left out (an untranslatable Orca id is "no id",
never a family) — 749 presets at v2.5.4. The 82 families v2.4.2's catalog had
for them under older ids (`BABB00` …) are carried over as retired. A library
preset whose chain names no filament id at all is an error line, not counted.
