// Pure-function helpers for the SliceModal's per-slot preset selection.
//
// Extracted out of `SliceModal.tsx` so they can be unit-tested directly and so
// the modal component file only exports React components (the
// `react-refresh/only-export-components` lint rule requires this for HMR to
// work correctly — exporting a non-component from a component file breaks
// fast-refresh).
//
// Selection rules:
// - Tier order is local → orca_cloud → cloud → standard. Local imports outrank
//   everything else because the user explicitly imported them for this install;
//   standard (bundled) is the final fallback.
// - The backend does NOT dedup tiers, so each helper walks all four and the
//   caller relies on the order, not a single merged list.
// - `pickProcessDefault` honours a 3MF's embedded process preset when it exists
//   and isn't printer-incompatible; otherwise the same process of the selected
//   printer (#4085), then the layer height nearest the file's – a match-on-printer
//   pick before unknown-compat – then plain priority.
// - `pickFilamentForSlot` partitions candidates into compatible/unknown vs
//   mismatch buckets and only consults the mismatch bucket when the compatible
//   bucket is empty (#1851).

import type { FamilyPresetRefs, PresetRef, PresetSource, UnifiedPreset, UnifiedPresetsResponse } from '../api/client';
import { colorsAreSimilar, filamentTypesCompatible, normalizeColorForCompare } from './amsHelpers';
import { presetCompatibility, printerPresetIdentity, type PrinterCompatibilityIndex } from './slicerPrinterMatch';
import type { PrinterParents } from './printerPresetParents';
import { presetIsOfFamily } from './sliceFarmFilter';
// `Slot` + the lookup priority live in utils/presetPickerUtils (BamDude's single
// source of truth for both the SliceModal and the calibration preset pickers);
// re-use them here rather than redefining a parallel copy.
import { TIER_ORDER as SLICE_MODAL_TIER_ORDER, type Slot } from './presetPickerUtils';

export type { Slot };
export { SLICE_MODAL_TIER_ORDER };

const TIER_BONUS: Record<PresetSource, number> = {
  local: 1.75,
  orca_cloud: 1.5,
  cloud: 1.0,
  standard: 0.5,
};

export function presetTiersForPrinter(source: PresetSource | null | undefined): readonly PresetSource[] {
  return source ? [source, ...SLICE_MODAL_TIER_ORDER.filter((tier) => tier !== source)] : SLICE_MODAL_TIER_ORDER;
}

export function pickDefault(by: UnifiedPresetsResponse, slot: Slot): PresetRef | null {
  for (const tier of SLICE_MODAL_TIER_ORDER) {
    const list = by[tier][slot];
    if (list.length > 0) {
      return { source: list[0].source, id: list[0].id };
    }
  }
  return null;
}

// Resolve a PresetRef back to its UnifiedPreset within the named slot, or null
// if it no longer resolves (e.g. the preset was deleted between the listing
// fetch and selection).
export function findPreset(
  by: UnifiedPresetsResponse,
  ref: PresetRef | null,
  slot: Slot,
): UnifiedPreset | null {
  if (!ref) return null;
  return by[ref.source][slot].find((p) => p.id === ref.id) ?? null;
}

// Find a preset by exact name across tiers (local → cloud → standard). Used to
// honour the printer / process preset names a 3MF was prepared with.
export function findPresetByName(
  by: UnifiedPresetsResponse,
  slot: Slot,
  name: string | null | undefined,
  opts?: { source?: PresetSource | null; keep?: (preset: UnifiedPreset) => boolean },
): PresetRef | null {
  if (!name) return null;
  for (const tier of presetTiersForPrinter(opts?.source)) {
    const p = by[tier][slot].find((x) => x.name === name && (opts?.keep?.(x) ?? true));
    if (p) return { source: p.source, id: p.id };
  }
  return null;
}

// Process default: honour the process preset the 3MF was prepared with
// (preferredName) when it's available and not incompatible with the selected
// printer; otherwise the presets compatible with the printer, then those whose
// compatibility is merely unknown, then plain priority. Keeps the pre-pick
// honest with both the embedded config and the printer filter instead of
// blindly taking list[0] (#1325). Among equally compatible presets the file
// keeps its quality (upstream #4085): the same process under this printer's
// name ("0.16mm High Quality @BBL X1C" → "… @BBL H3C") in any tier, then the
// layer height nearest the one the file's process is named with, in any tier
// too. A file that names none keeps to the tiers: the first with a preset for
// the printer, nearest 0.20 mm.
export function pickProcessDefault(
  by: UnifiedPresetsResponse,
  printerName: string | null,
  compatIndex: PrinterCompatibilityIndex,
  preferredName?: string | null,
  printerSource?: PresetSource | null,
): PresetRef | null {
  const preferred = findPresetByName(by, 'process', preferredName, {
    source: printerSource,
    keep: (p) => presetCompatibility(p, 'process', printerName, compatIndex) !== 'mismatch',
  });
  if (preferred) return preferred;
  const baseName = processBaseName(preferredName);
  const height = layerHeightOf(preferredName);
  for (const wanted of ['match', 'unknown'] as const) {
    const candidates = presetTiersForPrinter(printerSource).map((tier) =>
      by[tier].process.filter((p) => presetCompatibility(p, 'process', printerName, compatIndex) === wanted),
    );
    const chosen =
      (baseName ? candidates.flat().find((p) => processBaseName(p.name) === baseName) : undefined) ??
      (height !== null
        ? preferLayerHeight(candidates.flat(), height)
        : preferLayerHeight(candidates.find((list) => list.length > 0) ?? [], DEFAULT_LAYER_HEIGHT_MM));
    if (chosen) return { source: chosen.source, id: chosen.id };
  }
  return pickDefault(by, 'process');
}

/** A process preset's name without the printer it is for: "0.16mm High Quality" of
 *  "0.16mm High Quality @BBL X1C"; null for a name that says no printer. */
function processBaseName(name: string | null | undefined): string | null {
  const at = name?.indexOf(' @') ?? -1;
  return name && at > 0 ? name.slice(0, at).trim().toLowerCase() : null;
}

/** The listing narrowed to the presets `keep` lets through, one slot at a time. */
function narrowed(by: UnifiedPresetsResponse, slot: Slot, keep: (p: UnifiedPreset) => boolean): UnifiedPresetsResponse {
  const out = { ...by };
  for (const tier of SLICE_MODAL_TIER_ORDER) out[tier] = { ...by[tier], [slot]: by[tier][slot].filter(keep) };
  return out;
}

/**
 * The printer's last automatic step (spec slicing-setup R5, §4.4.4): over the
 * WHOLE catalogue — the source and farm filters never steer a printer pick —
 * a machine preset with a 0.4 mm nozzle, in source order; then any machine
 * preset; never a model card ("Bambu Lab A1"), so a catalogue of cards only
 * picks nothing. `nozzles` – the sizes an order's group may be printed with, in
 * its order: a 0.4 among them first, then the others; without a preset for any
 * of them it is the ordinary pick.
 */
export function pickPrinterFallback(
  by: UnifiedPresetsResponse,
  parentsBySource: Partial<Record<PresetSource, PrinterParents | null>>,
  nozzles: readonly string[] = [],
): PresetRef | null {
  const machines = SLICE_MODAL_TIER_ORDER.flatMap((tier) =>
    by[tier].printer
      .map((p) => ({ p, identity: printerPresetIdentity(p.name, parentsBySource[p.source] ?? null) }))
      .filter((x) => x.identity !== null),
  );
  const sizes = nozzles.map((size) => Number(size.replace(',', '.')));
  const wanted = [...sizes.filter((size) => size === 0.4), ...sizes, 0.4];
  const chosen =
    wanted.map((size) => machines.find((x) => Number(x.identity?.nozzle) === size)).find((found) => found !== undefined) ??
    machines[0];
  return chosen ? { source: chosen.p.source, id: chosen.p.id } : null;
}

/**
 * A field's process pick (spec slicing-setup R5): a usable file process from
 * the whole catalogue; then, for a file made for another printer, the same
 * process of this one (upstream #4085), the offer's before the catalogue's;
 * then `pickProcessDefault` over the field's pick offer, accepted only when it
 * fits the printer; then `pickProcessDefault` over the whole catalogue — or,
 * with `fittingOnly` (calibration), over the presets that are not a mismatch
 * only, and nothing when none is.
 */
export function pickProcessForField(
  by: UnifiedPresetsResponse,
  pickKeep: (p: UnifiedPreset) => boolean,
  printerName: string | null,
  compatIndex: PrinterCompatibilityIndex,
  opts?: { file?: { ref?: PresetRef | null; name?: string | null }; fittingOnly?: boolean; printerSource?: PresetSource | null },
): PresetRef | null {
  const fits = (p: UnifiedPreset | null) =>
    p !== null && presetCompatibility(p, 'process', printerName, compatIndex) !== 'mismatch';
  // The ref a record names, then the name the file carries — each only while
  // it is listed and fits the printer.
  const fileRef = opts?.file?.ref;
  if (fileRef && fits(findPreset(by, fileRef, 'process'))) return fileRef;
  const named = findPresetByName(by, 'process', opts?.file?.name, { source: opts?.printerSource, keep: fits });
  if (named) return named;
  const fileName = opts?.file?.name ?? findPreset(by, fileRef ?? null, 'process')?.name ?? null;
  const pick = (listing: UnifiedPresetsResponse) =>
    pickProcessDefault(listing, printerName, compatIndex, fileName, opts?.printerSource);
  const offered = narrowed(by, 'process', pickKeep);
  const baseName = processBaseName(fileName);
  if (baseName) {
    const sameProcess = (p: UnifiedPreset) => fits(p) && processBaseName(p.name) === baseName;
    for (const listing of [offered, by]) {
      const namesakes = narrowed(listing, 'process', sameProcess);
      const same = pick(namesakes);
      if (same) return same;
    }
  }
  const fromOffer = pick(offered);
  if (fromOffer && fits(findPreset(offered, fromOffer, 'process'))) return fromOffer;
  return pick(opts?.fittingOnly ? narrowed(by, 'process', (p) => fits(p)) : by);
}

/**
 * The filament of an order's group: a preset of the first of `materials` there is one for, which fits the
 * printer. A preset that states no material is none of them. Nothing – the caller falls back.
 */
export function pickFilamentOfMaterials(
  by: UnifiedPresetsResponse,
  materials: readonly string[],
  printerName: string | null,
  compatIndex: PrinterCompatibilityIndex,
  printerSource?: PresetSource | null,
): PresetRef | null {
  for (const material of materials) {
    const stated = narrowed(
      by,
      'filament',
      (p) =>
        Boolean(p.filament_type?.trim()) &&
        !statesDifferentMaterial(p, material) &&
        presetCompatibility(p, 'filament', printerName, compatIndex) !== 'mismatch',
    );
    const ref = pickFilamentForSlot(stated, { type: material, color: '' }, printerName, compatIndex, printerSource);
    if (ref) return ref;
  }
  return null;
}

/**
 * Calibration's filament pick (spec slicing-setup r5 D6, §7.2): a preset of
 * the loaded slot's FAMILY — by the family-only test, never by material — that
 * is not a mismatch for the printer; a match before an unknown, in source
 * order. Nothing qualifies → no pick, and the field waits for a person.
 */
export function pickFamilyFilament(
  by: UnifiedPresetsResponse,
  refs: FamilyPresetRefs | undefined,
  printerName: string | null,
  compatIndex: PrinterCompatibilityIndex,
  printerSource?: PresetSource | null,
): PresetRef | null {
  if (!refs) return null;
  for (const wanted of ['match', 'unknown'] as const) {
    for (const tier of presetTiersForPrinter(printerSource)) {
      const p = by[tier].filament.find(
        (f) => presetIsOfFamily(f, refs) && presetCompatibility(f, 'filament', printerName, compatIndex) === wanted,
      );
      if (p) return { source: p.source, id: p.id };
    }
  }
  return null;
}

// Bambu's default layer height, the one its own presets are named "Standard"
// at. Used only to order candidates that are equally valid.
const DEFAULT_LAYER_HEIGHT_MM = 0.2;

// Leading "<n>mm" on a process preset name — "0.20mm Standard @BBL X1C".
const PROCESS_LAYER_HEIGHT = /^\s*([\d.]+)\s*mm\b/i;

function layerHeightOf(name: string | null | undefined): number | null {
  const height = Number.parseFloat(PROCESS_LAYER_HEIGHT.exec(name ?? '')?.[1] ?? '');
  return Number.isFinite(height) && height > 0 ? height : null;
}

/**
 * The best of a set of process presets that are all equally compatible
 * (upstream e9daa212, #2982).
 *
 * Tier order says which SOURCE to prefer, but within a tier the list is
 * alphabetical, and Bambu's naming puts the finest layer height first: the
 * auto-pick landed on `0.08mm Extra Fine` for an X1C and `0.06mm Fine` for an
 * A1 mini — correct presets, the slowest the slicer ships. The height nearest
 * the target (the file's own, else 0.2mm) wins; ties go to the coarser (faster)
 * height, then to the earlier name. A name with no readable height sorts last
 * but stays eligible — an imported "My Draft" must be pickable when it is the
 * only candidate.
 */
function preferLayerHeight(candidates: UnifiedPreset[], target: number): UnifiedPreset | null {
  let best: UnifiedPreset | null = null;
  let bestDistance = Number.POSITIVE_INFINITY;
  let bestHeight = Number.NEGATIVE_INFINITY;
  for (const p of candidates) {
    const height = layerHeightOf(p.name);
    const distance = height === null ? Number.POSITIVE_INFINITY : Math.abs(height - target);
    if (best == null || distance < bestDistance || (distance === bestDistance && height !== null && height > bestHeight)) {
      best = p;
      bestDistance = distance;
      bestHeight = height ?? Number.NEGATIVE_INFINITY;
    }
  }
  return best;
}

/**
 * True when `preset` states a material and it is not the BASE MATERIAL the
 * plate slot asks for (upstream e9daa212, #2982).
 *
 * ⚠️ "The same material" is the base type both sides state — PLA, PETG, ABS
 * — through the equivalence group dispatch routing uses
 * (`filamentTypesCompatible`: PA-CF / PA12-CF / PAHT-CF), never a profile or
 * a filament family. A Generic PETG and a Bambu PETG HF are both PETG.
 *
 * Three-valued in effect: a preset that states no material is "unknown", not
 * "different", and stays eligible — 32 profiles in the shipped BBL bundle
 * inherit from a parent it does not contain.
 */
export function statesDifferentMaterial(
  preset: Pick<UnifiedPreset, 'filament_type'>,
  requiredType: string,
): boolean {
  const required = (requiredType ?? '').trim().toUpperCase();
  const stated = (preset.filament_type ?? '').trim().toUpperCase();
  return Boolean(required) && Boolean(stated) && !filamentTypesCompatible(stated, required);
}

/**
 * The filament preset the source project NAMES for a slot, when it can stand as
 * that slot's default: it is in the listing, it is not made for another printer
 * than the selected one, and it does not state another material than the plate
 * asks for. `null` otherwise — the caller falls back to `pickFilamentForSlot`.
 *
 * The filament counterpart of honouring the embedded printer and process names
 * (#1325); a file written by "Assemble project" names the preset chosen there.
 *
 * ⚠️ The file names a preset by NAME, and a name is not an identity: Bambu
 * Cloud lists the stock presets under the names the bundle uses, and the two
 * are different content (never merged, never one standing for the other). So
 * the name is resolved to one preset, in this order:
 *   1. `origin.built` — the preset the project was built from (the assembly
 *      record's own `{source, id}`), while it is listed and still carries the
 *      name the file states;
 *   2. the only listed preset of that name, when one source holds it;
 *   3. among namesakes, the one in the source of the chosen printer preset
 *      (`origin.printerSource`).
 * A name several sources hold with none of these to tell them apart answers
 * `null`: tier order alone never picks between namesakes.
 */
export function pickEmbeddedFilament(
  by: UnifiedPresetsResponse,
  embeddedName: string | null | undefined,
  required: { type: string },
  printerName: string | null,
  compatIndex: PrinterCompatibilityIndex,
  origin?: { built?: PresetRef | null; printerSource?: PresetSource | null },
): PresetRef | null {
  if (!embeddedName) return null;
  const built = findPreset(by, origin?.built ?? null, 'filament');
  const namesakes = SLICE_MODAL_TIER_ORDER.flatMap((tier) => by[tier].filament.filter((p) => p.name === embeddedName));
  const preset =
    built && built.name === embeddedName
      ? built
      : namesakes.length === 1
        ? namesakes[0]
        : (namesakes.find((p) => p.source === origin?.printerSource) ?? null);
  if (!preset) return null;
  const ref: PresetRef = { source: preset.source, id: preset.id };
  if (statesDifferentMaterial(preset, required.type)) return null;
  if (presetCompatibility(preset, 'filament', printerName, compatIndex) === 'mismatch') return null;
  return ref;
}

export function pickFilamentForSlot(
  by: UnifiedPresetsResponse,
  required: { type: string; color: string },
  printerName: string | null,
  compatIndex: PrinterCompatibilityIndex,
  printerSource?: PresetSource | null,
): PresetRef | null {
  // Score every filament preset against the plate slot's required (type,
  // colour) and pick the highest. Mirrors the AMS slot-mapping match in the
  // print/schedule modal: type match dominates, exact-colour-match bumps over
  // similar-colour-match, and a small per-tier bonus breaks ties so cloud user
  // customisations win over standard bundled fallbacks of equal merit.
  //
  // Compatibility is a hard partition, not a soft penalty (#1851). The legacy
  // -100 demote let a printer-mismatched preset still win when the plate's
  // (type, colour) happened to match it better than the colour-default standard
  // preset on the right printer — e.g. an unused slot whose embedded colour
  // matched `Generic PLA @BBL H2C` but not the off-the-shelf
  // `Bambu PLA Basic @BBL A1`. The propagated slot-1 then poisoned every unused
  // slot via `substitute_unused_plate_filaments`, and the CLI rejected the
  // slice with "filament preset Generic PLA @BBL H2C (slot 1) is not compatible
  // with printer Bambu Lab A1 0.4 nozzle". Hard-skipping mismatches while we
  // still have any compatible/unknown candidate eliminates that poisoning at the
  // source; the mismatch tier is only consulted when no printer-correct
  // alternative exists, which preserves the graceful-degrade behaviour for
  // preset registries that genuinely have nothing for the selected printer.
  //
  // Material is the second hard partition (upstream e9daa212, #2982). A preset
  // stating a material the plate did not ask for is not a worse answer but the
  // wrong one — wrong nozzle and bed temperature, wrong flow. As a missed +10
  // it lost to a colour hit plus a tier bonus: an A1 mini was offered
  // `Bambu PETG Basic` for a PLA plate. "The same material" is the base type
  // (see `statesDifferentMaterial`); an exact type still earns the +10, so it
  // outranks an equivalent one within the partition. A preset stating NO
  // material stays eligible, the same asymmetry `presetCompatibility` applies
  // to printers.
  const reqType = required.type.trim().toUpperCase();
  const reqColor = normalizeColorForCompare(required.color);

  let bestCompatible: { ref: PresetRef; score: number } | null = null;
  let bestMismatch: { ref: PresetRef; score: number } | null = null;
  let bestWrongType: { ref: PresetRef; score: number } | null = null;
  let bestWrongTypeMismatch: { ref: PresetRef; score: number } | null = null;
  for (const tier of SLICE_MODAL_TIER_ORDER) {
    for (const p of by[tier].filament) {
      let score = 0;
      const presetType = (p.filament_type ?? '').trim().toUpperCase();
      const presetColor = normalizeColorForCompare(p.filament_colour ?? '');
      if (reqType && presetType && reqType === presetType) score += 10;
      if (reqColor && presetColor) {
        if (presetColor === reqColor) score += 5;
        else if (colorsAreSimilar(p.filament_colour ?? '', required.color)) score += 2;
      }
      const fit = presetCompatibility(p, 'filament', printerName, compatIndex);
      // A source preference breaks ties without outranking material or color.
      score += p.source === printerSource && fit === 'match' ? 2 : TIER_BONUS[tier];
      const ref = { source: p.source, id: p.id };
      if (statesDifferentMaterial(p, reqType)) {
        // Still split by printer (upstream 11013d59c, #3234): with no preset of
        // the plate's material at all, a pick for another printer is refused
        // by the slicer outright, so it must not beat one the selected printer
        // can take.
        if (fit === 'mismatch') {
          if (bestWrongTypeMismatch == null || score > bestWrongTypeMismatch.score) {
            bestWrongTypeMismatch = { ref, score };
          }
        } else if (bestWrongType == null || score > bestWrongType.score) {
          bestWrongType = { ref, score };
        }
      } else if (fit === 'mismatch') {
        if (bestMismatch == null || score > bestMismatch.score) {
          bestMismatch = { ref, score };
        }
      } else if (bestCompatible == null || score > bestCompatible.score) {
        bestCompatible = { ref, score };
      }
    }
  }
  if (bestCompatible != null) return bestCompatible.ref;
  if (bestMismatch != null) return bestMismatch.ref;
  // Nothing of the right material anywhere. Better a wrong-material preset the
  // user can see and change than a null the dialog renders as an empty slot.
  if (bestWrongType != null) return bestWrongType.ref;
  if (bestWrongTypeMismatch != null) return bestWrongTypeMismatch.ref;
  // Final fallback when there are no filament presets at all (empty registry) —
  // pickDefault returns null in that case too, but keeping the call mirrors the
  // rest of the picker logic for shape consistency.
  return pickDefault(by, 'filament');
}

/**
 * The same pick over only the presets `keep` offers — the ones of filaments
 * that are loaded, while "only loaded filaments" is on (upstream 7f00816f7).
 * `null` when nothing offered suits the slot: the picker itself degrades to a
 * wrong material or another printer's preset when that is all it has, and a
 * loaded PETG is no answer for a PLA slot (#2982) — the caller then picks from
 * the whole listing as it always did.
 */
export function pickOfferedFilamentForSlot(
  by: UnifiedPresetsResponse,
  keep: (preset: UnifiedPreset) => boolean,
  required: { type: string; color: string },
  printerName: string | null,
  compatIndex: PrinterCompatibilityIndex,
  printerSource?: PresetSource | null,
): PresetRef | null {
  const offered = { ...by };
  for (const tier of SLICE_MODAL_TIER_ORDER) {
    offered[tier] = { ...by[tier], filament: by[tier].filament.filter(keep) };
  }
  const ref = pickFilamentForSlot(offered, required, printerName, compatIndex, printerSource);
  const preset = findPreset(offered, ref, 'filament');
  if (!ref || !preset) return null;
  if (statesDifferentMaterial(preset, required.type)) return null;
  if (presetCompatibility(preset, 'filament', printerName, compatIndex) === 'mismatch') return null;
  return ref;
}
