import { useMemo } from 'react';
import { useQuery } from '@tanstack/react-query';
import { getColorName } from '../utils/colors';
import {
  sortByRemainAscending,
  remainSortKey,
  colorQuality,
  COLOR_QUALITY_MAX,
  normalizeColor,
  normalizeColorForCompare,
  formatSlotLabel,
  getGlobalTrayId,
  matchLoadedExtruderTray,
  filamentRequirementMatches,
  filamentColorMatches,
  declaredColor,
  declaredTrayInfoIdx,
  isAmsHtUnit,
} from '../utils/amsHelpers';
import { api } from '../api/client';
import type { ExternalInputSettings, PrinterStatus } from '../api/client';
import { externalInputName } from '../utils/externalInput';
import { NO_LAYOUT, externalSlotIndex, layoutGlobalTrayId, rackLabel, trayLayoutOf } from '../utils/trayIds';
import type { TrayLayout } from '../utils/trayIds';
import type { RackGroupInfo } from '../components/PrintModal/types';

/**
 * Build loaded filaments list from printer status (non-hook version).
 * Extracts filaments from all AMS units (regular and HT) and external spool.
 */
export function buildLoadedFilaments(
  printerStatus: PrinterStatus | undefined,
  /** A person's names of the printer's external inputs (#3874): display only, for the slot labels. */
  externalInputs?: ExternalInputSettings,
): LoadedFilament[] {
  const filaments: LoadedFilament[] = [];
  const amsExtruderMap = printerStatus?.ams_extruder_map;
  // A direct-connected rack (H3C, P3C): one toolhead, never "two nozzles" — its
  // nine external inputs are PrintTools, not a left and a right extruder.
  const layout = trayLayoutOf(printerStatus);
  // Dual-nozzle detection (#1257 — upstream `080176c6`). The backend always
  // emits a 2-entry `nozzles` array (default-stub second entry on single-nozzle
  // printers), so `length` alone is not a reliable signal. Real second-nozzle
  // hardware populates `nozzles[1].nozzle_diameter` (MQTT extruder 1, the left
  // nozzle) from `device.nozzle.info` or the older `left_nozzle_diameter`
  // field; without that, the entry stays at its empty
  // default. Belt-and-braces: a populated `ams_extruder_map` (dual-nozzle with
  // AMS) and `vt_tray.length > 1` (only dual-nozzle hardware exposes multiple
  // external feeds) each independently imply dual-nozzle — keep them as
  // fallbacks for any firmware rev that surfaces one signal but not the other.
  // Affects X2D, H2D, X2 Pro running without AMS: previously they fell through
  // to `extruderId=undefined` for external spools and the nozzle-aware filter
  // rejected every candidate because `undefined !== 0/1`.
  const hasDualNozzle = !layout.directRack && (
    Boolean(printerStatus?.nozzles?.[1]?.nozzle_diameter)
    || (amsExtruderMap && Object.keys(amsExtruderMap).length > 0)
    || (printerStatus?.vt_tray?.length ?? 0) > 1
    || printerStatus?.vt_tray?.some(tray => tray.id === 255));

  // Add filaments from all AMS units (regular and HT)
  printerStatus?.ams?.forEach((amsUnit) => {
    const isHt = isAmsHtUnit(amsUnit.id); // the unit id, not how many trays it listed
    amsUnit.tray.forEach((tray) => {
      if (tray.tray_type) {
        // The spool, not the advertisement: under the backup-compatibility
        // policy the live fields are what the printer was TOLD, and `actual`
        // is what is really on the spool holder. Mapping, the low-filament
        // reader and every routing decision are about the spool.
        const actual = tray.actual ?? null;
        const color = normalizeColor(actual?.tray_color ?? tray.tray_color);
        const trayGlobalId = layout.directRack
          ? layoutGlobalTrayId(layout, amsUnit.id, tray.id)
          : getGlobalTrayId(amsUnit.id, tray.id, false);
        filaments.push({
          type: tray.routing_type || actual?.tray_type || tray.tray_type,
          color,
          colorName: getColorName(color, tray.tray_sub_brands, actual?.tray_info_idx ?? tray.tray_info_idx),
          amsId: amsUnit.id,
          trayId: tray.id,
          isHt,
          isExternal: false,
          label: rackLabel(layout, trayGlobalId) ?? formatSlotLabel(amsUnit.id, tray.id, isHt, false),
          globalTrayId: trayGlobalId,
          trayInfoIdx: (actual?.tray_info_idx ?? tray.tray_info_idx) || '',
          traySubBrands: tray.tray_sub_brands || '',
          extruderId: layout.directRack ? 0 : amsExtruderMap?.[String(amsUnit.id)],
          remain: tray.remain ?? -1,
          advertisedColor: actual ? normalizeColor(tray.tray_color) : undefined,
          advertisedTrayInfoIdx: actual ? tray.tray_info_idx || '' : undefined,
        });
      }
    });
  });

  // Add external spool(s) if loaded
  for (const extTray of printerStatus?.vt_tray ?? []) {
    if (extTray.tray_type) {
      const color = normalizeColor(extTray.tray_color);
      const trayId = extTray.id ?? 254;
      filaments.push({
        type: extTray.routing_type || extTray.tray_type,
        color,
        colorName: getColorName(color, extTray.tray_sub_brands, extTray.tray_info_idx),
        amsId: -1,
        // The index the input is stored under (254 -> 0, 255 -> 1, 247-253 -> 2-8).
        trayId: externalSlotIndex(trayId),
        isHt: false,
        isExternal: true,
        label: externalInputName(externalInputs, trayId)
          ?? rackLabel(layout, trayId) ?? (hasDualNozzle ? (trayId === 254 ? 'Ext-L' : 'Ext-R') : 'External'),
        globalTrayId: trayId,
        trayInfoIdx: extTray.tray_info_idx || '',
        traySubBrands: extTray.tray_sub_brands || '',
        extruderId: layout.directRack ? 0 : hasDualNozzle ? (255 - trayId) : undefined,
        remain: extTray.remain ?? -1,
      });
    }
  }

  return filaments;
}

/**
 * Compute AMS mapping for a printer given filament requirements and printer status.
 * This is a non-hook version that can be called imperatively (e.g., in a loop for multiple printers).
 *
 * Priority: unique tray_info_idx match > exact color match > similar color match > type-only match
 *
 * The tray_info_idx is a filament type identifier stored in the 3MF file when the user
 * slices (e.g., "GFA00" for generic PLA, "P4d64437" for custom presets). If the same
 * tray_info_idx appears in only ONE available tray, we use that tray. If multiple trays
 * have the same tray_info_idx (e.g., two spools of generic PLA), we fall back to color
 * matching among those trays.
 *
 * @param filamentReqs - Required filaments from the 3MF file
 * @param printerStatus - Current printer status with AMS information
 * @returns AMS mapping array or undefined if no mapping needed
 */
export function computeAmsMapping(
  filamentReqs: { filaments: FilamentRequirement[] } | undefined,
  printerStatus: PrinterStatus | undefined,
  preferLowest = false
): number[] | undefined {
  const loadedFilaments = buildLoadedFilaments(printerStatus);
  if (loadedFilaments.length === 0) return undefined;

  // FTS routes any AMS slot to any extruder, so per-nozzle slot restriction
  // doesn't apply when it's installed (upstream #1162).
  const ftsActive = printerStatus?.fila_switch?.installed === true;

  // No manual overrides on this path — it maps a printer the user is not looking
  // at (per-printer fan-out), so there is no panel in which to override a slot.
  return buildAmsMapping(
    buildFilamentComparison(
      filamentReqs,
      loadedFilaments,
      {},
      ftsActive,
      printerStatus?.tray_now,
      preferLowest,
      trayLayoutOf(printerStatus),
    )
  );
}

/**
 * Represents a loaded filament in the printer's AMS/HT/External spool holder.
 */
export interface LoadedFilament {
  type: string;
  color: string;
  colorName: string;
  amsId: number;
  trayId: number;
  isHt: boolean;
  isExternal: boolean;
  label: string;
  globalTrayId: number;
  /** Unique spool identifier (e.g., "GFA00", "P4d64437") */
  trayInfoIdx?: string;
  /** Filament subtype name (e.g., "PLA Basic", "PLA Matte", "PETG HF") */
  traySubBrands?: string;
  /** Extruder ID for dual-nozzle printers (0=right, 1=left) */
  extruderId?: number;
  /**
   * Remaining filament, 0-100. ``-1`` when the printer cannot measure it
   * (no RFID / calibration off). Only consumed by the "prefer lowest
   * remaining filament" auto-match tiebreaker.
   */
  remain?: number;
  /** Live colour the printer was told (backup-compatibility emulation); set only when `color` came from `actual`. */
  advertisedColor?: string;
  advertisedTrayInfoIdx?: string;
}

/**
 * Represents a required filament from the 3MF file.
 */
export interface FilamentRequirement {
  slot_id: number;
  type: string;
  color: string;
  used_grams: number;
  /** Unique spool identifier from slicing (e.g., "GFA00", "P4d64437") */
  tray_info_idx?: string;
  /** Target nozzle for dual-nozzle printers (0=right, 1=left) */
  nozzle_id?: number;
  /** Structured material of the resolved profile family, e.g. PETG. */
  filament_type?: string;
  /** The operator allowed a base-material match, so the profile id plays no part. */
  ignore_profile?: boolean;
  /** Keep the slicer's family/profile identity strict unless base matching was enabled. */
  strict_profile_match?: boolean;
  /** Reject a differently-coloured loaded slot instead of merely warning. */
  strict_color_match?: boolean;
  /** Filament group this slot prints in, on a nozzle-rack machine (upstream
   *  #1784). The group is the slicer's logical nozzle, so it is what a rack
   *  position gets chosen for. Absent on every other model. */
  group_id?: number;
  /** What that group needs of a hotend, for filtering the rack positions it
   *  can be sent to. */
  group?: RackGroupInfo;
}

/**
 * Status of filament comparison between required and loaded.
 */
export type FilamentStatus = 'match' | 'type_only' | 'mismatch' | 'empty';

function loadedFilamentMatches(req: FilamentRequirement, loaded: LoadedFilament): boolean {
  return filamentRequirementMatches(req, loaded);
}

/**
 * Result of comparing a required filament with loaded filaments.
 */
export interface FilamentComparison extends FilamentRequirement {
  loaded: LoadedFilament | undefined;
  hasFilament: boolean;
  typeMatch: boolean;
  colorMatch: boolean;
  status: FilamentStatus;
  isManual: boolean;
}

interface FilamentRequirementsResponse {
  filaments: FilamentRequirement[];
}

interface UseFilamentMappingResult {
  /** List of all filaments loaded in the printer */
  loadedFilaments: LoadedFilament[];
  /** Comparison results for each required filament */
  filamentComparison: FilamentComparison[];
  /** AMS mapping array for the print command */
  amsMapping: number[] | undefined;
  /** Whether any required filament type is not loaded */
  hasTypeMismatch: boolean;
  /** Whether any required filament has a color mismatch */
  hasColorMismatch: boolean;
}

/**
 * Hook to build loaded filaments list from printer status.
 * Extracts filaments from all AMS units (regular and HT) and external spool.
 *
 * Internal — only ``useFilamentMapping`` consumes it; nobody outside this
 * module needs the bare loaded-list view.
 */
function useLoadedFilaments(
  printerStatus: PrinterStatus | undefined,
  externalInputs?: ExternalInputSettings,
): LoadedFilament[] {
  return useMemo(() => {
    return buildLoadedFilaments(printerStatus, externalInputs);
  }, [printerStatus, externalInputs]);
}

/**
 * Hook to compare required filaments with loaded filaments and build AMS mapping.
 * Handles both auto-matching and manual overrides.
 *
 * @param filamentReqs - Required filaments from the 3MF file
 * @param printerStatus - Current printer status with AMS information
 * @param manualMappings - Manual slot overrides (slot_id -> globalTrayId)
 */
/**
 * Compare required filaments with loaded filaments (non-hook version).
 *
 * Tray assignment is **stateful across the list** - a tray matched to one slot is
 * not offered to the next - so this must run over exactly the slots of ONE print,
 * never a union of several plates. Two plates that share a colour on different
 * slots would otherwise compete for the same tray and one would fall through to
 * a worse match, or to none (upstream #2551).
 *
 * Extracted so the per-plate path, the per-printer fan-out (`computeAmsMapping`)
 * and the panel hook (`useFilamentMapping`) all run the identical matcher.
 */
export function buildFilamentComparison(
  filamentReqs: { filaments: FilamentRequirement[] } | undefined,
  loadedFilaments: LoadedFilament[],
  manualMappings: Record<number, number>,
  ftsActive = false,
  trayNow?: number,
  preferLowest = false,
  // The printer's numbering: on a direct rack tray_now 255 can be PrintTool 1's input.
  layout: TrayLayout = NO_LAYOUT,
): FilamentComparison[] {
  if (!filamentReqs?.filaments || filamentReqs.filaments.length === 0) return [];
  // FTS makes AMS reach both nozzles, not external feed supported.  Keep this
  // matcher aligned with the server resolver so auto-selection cannot pin an
  // external spool which firmware will refuse at dispatch.
  const routableFilaments = ftsActive ? loadedFilaments.filter((source) => !source.isExternal) : loadedFilaments;
  if (filamentReqs.filaments.some(req => req.ignore_profile || req.strict_profile_match)) {
    return buildPolicyComparison(filamentReqs.filaments, loadedFilaments, manualMappings, ftsActive, preferLowest);
  }

  // One-colour print: default the auto-mapping to the spool already loaded
  // in the extruder (tray_now) rather than slot 0. See matchLoadedExtruderTray.
  const isSingleFilament = filamentReqs.filaments.length === 1;

  // Track which trays have been assigned to avoid duplicates
  // First, mark all manually assigned trays as used
  const usedTrayIds = new Set<number>(Object.values(manualMappings));

  // Manual overrides first, then two passes (C28, upstream #3917): every slot takes its good
  // match (the extruder's own tray, the exact colour) before any slot falls back, so a
  // fallback can never take the tray a later slot matches exactly. A fallback takes, in the
  // owner's order the server ranks by, the lowest remaining when that is on, then the
  // nearest colour, then the tray order – a similar colour has no rank above the remaining
  // (G03 R6-L1).
  const results: (FilamentComparison | undefined)[] = filamentReqs.filaments.map((req) => {
    const slotId = req.slot_id || 0;

    // Check if there's a manual override for this slot
    if (slotId > 0 && manualMappings[slotId] !== undefined) {
      const manualTrayId = manualMappings[slotId];
      const manualLoaded = loadedFilaments.find((f) => f.globalTrayId === manualTrayId);

      if (manualLoaded) {
        if (ftsActive && manualLoaded.isExternal) {
          // Preserve a saved pin visibly, but never treat it as a valid
          // assignment. The authoritative preview names the FTS refusal.
          return {
            ...req,
            loaded: manualLoaded,
            hasFilament: false,
            typeMatch: false,
            colorMatch: false,
            status: 'mismatch',
            isManual: true,
          };
        }
        const typeMatch = loadedFilamentMatches(req, manualLoaded);
        const colorMatch = filamentColorMatches(req, manualLoaded);

        let status: FilamentStatus;
        if (typeMatch && colorMatch) {
          status = 'match';
        } else if (typeMatch) {
          status = 'type_only';
        } else {
          status = 'mismatch';
        }

        return {
          ...req,
          // A strict-colour change must actively unassign a manually picked
          // wrong-colour tray; otherwise the dialog would pin a mapping the
          // backend correctly rejects at dispatch.
          loaded: req.strict_color_match && !colorMatch ? undefined : manualLoaded,
          hasFilament: !(req.strict_color_match && !colorMatch),
          typeMatch,
          colorMatch,
          status,
          isManual: true,
        };
      }
    }
    return undefined;
  });

  // The trays a slot may take now, in the order ties are broken by.
  // IMPORTANT: Exclude trays that are already assigned (manually or auto)
  const availableFor = (req: FilamentRequirement): LoadedFilament[] => {
    // Get available trays (not already used)
    let available = routableFilaments.filter((f) => !usedTrayIds.has(f.globalTrayId));

    // Nozzle-aware filtering: restrict to trays on the correct nozzle.
    // This is a hard filter - cross-nozzle assignment causes print failures.
    // Skip when an FTS is installed: it can route any slot to either extruder.
    if (req.nozzle_id != null && !ftsActive) {
      available = available.filter((f) => f.extruderId === req.nozzle_id);
    }

    // "Prefer lowest remaining filament": drain the emptiest compatible spool
    // first. Sorting the candidate pool rather than each match tier keeps the
    // priority order above intact — this only ever breaks ties WITHIN a tier
    // and can never promote a worse match. Same ordering the backend reaches
    // through `print_scheduler._prefer_lowest_sort_key` (imported by
    // `filament_preflight`), so the tray ranked first here is the one routing
    // would reach for.
    if (preferLowest) {
      available = sortByRemainAscending(available);
    }
    return available;
  };

  // Among the trays of one tier: «lowest remaining first» when it is on (the list is
  // already in that order), then the nearest colour (C28), then tray order – the order the
  // server's routing ranks by.
  const nearest = (req: FilamentRequirement, candidates: LoadedFilament[]): LoadedFilament | undefined => {
    let best: LoadedFilament | undefined;
    let bestRemain = 0;
    let bestQuality = 0;
    for (const f of candidates) {
      const remain = preferLowest ? remainSortKey(f) : 0;
      const quality = trayColorQuality(req, f);
      if (!best || remain < bestRemain || (remain === bestRemain && quality > bestQuality)) {
        best = f;
        bestRemain = remain;
        bestQuality = quality;
      }
    }
    return best;
  };

  // Pass 1. Priority: the extruder's own tray (one-colour print) > exact colour, with the
  // slicer's tray_info_idx first. A similar colour is pass 2's: the server ranks it below
  // «lowest remaining first», and so must this (G03 R6-L1).
  //
  // ⚠️ `ignore_profile` drops the idx out of the search entirely, which skips
  // the preference branch below: once the operator has allowed a base-material
  // match the profile is neither a condition nor a priority — the backend
  // ranks by colour among material-compatible trays and so must this, or the
  // dialog pins a spool the dispatcher would have passed over.
  const goodMatch = (req: FilamentRequirement, available: LoadedFilament[]): LoadedFilament | undefined => {
    const reqTrayInfoIdx = req.ignore_profile ? '' : req.tray_info_idx || '';

    const extruderTray = isSingleFilament
      ? matchLoadedExtruderTray(req, available, trayNow, layout)
      : undefined;
    if (extruderTray && loadedFilamentMatches(req, extruderTray) && filamentColorMatches(req, extruderTray)) {
      return extruderTray;
    }

    // Trays carrying the slicer's tray_info_idx.
    //
    // A unique idx match used to be taken as definitive, on the premise
    // "same preset = same spool = same colour" (#2687). The premise is false:
    // an idx names the filament VARIANT, not a spool — GFA00 is PLA Basic,
    // GFA01 PLA Matte, GFA17 PLA Translucent, in every colour Bambu sells. With
    // one Matte spool loaded, every Matte requirement matched it whatever colour
    // it was, and the comparison below never ran — so the panel showed "(Ready)"
    // with a green tick for red-required-on-green-loaded, while picking that
    // same tray by hand reported the mismatch honestly.
    //
    // The asymmetry gave it away: the >1 branch already compared colour. Only
    // uniqueness was trusted to imply it. Every idx candidate is classified the
    // same way now, so the variant still decides *selection* among colour-
    // agreeing trays (#2650 — Basic is not Matte) without deciding the verdict.
    const tiers = (pool: LoadedFilament[]) =>
      // В1 (owner, 2026-09-30): the profile and colour the operator DECLARED
      // for AMS backup rank a tray as exact — the server does the same.
      pool.find(
        (f) =>
          loadedFilamentMatches(req, f) &&
          normalizeColorForCompare(declaredColor(f)) === normalizeColorForCompare(req.color)
      );
    return (
      (reqTrayInfoIdx ? tiers(available.filter((f) => declaredTrayInfoIdx(f) === reqTrayInfoIdx)) : undefined) ??
      tiers(available)
    );
  };

  // Pass 2: no exact colour – the lowest remaining when that is on, then the nearest colour of
  // the type; under a strict colour match only a colour no eye tells apart (`forcedColorsMatch`,
  // #3763 – the exact one is pass 1's). The right variant in another colour has no rank of its
  // own: the server's routing gives the profile none either.
  const fallbackMatch = (req: FilamentRequirement, available: LoadedFilament[]): LoadedFilament | undefined =>
    nearest(req, available.filter((f) =>
      loadedFilamentMatches(req, f) && (!req.strict_color_match || filamentColorMatches(req, f))));

  const autoResult = (
    req: FilamentRequirement, loaded: LoadedFilament | undefined, available: LoadedFilament[],
  ): FilamentComparison => {
    // Keep the colour reason visible while still leaving the mapping empty.
    // Otherwise strict-colour mode would correctly unassign the black spool
    // but misleadingly claim that PETG itself was missing.
    const strictColorMismatch =
      req.strict_color_match === true &&
      !loaded &&
      available.some((f) => loadedFilamentMatches(req, f));

    // Mark this tray as used so it won't be assigned to another slot
    if (loaded) {
      usedTrayIds.add(loaded.globalTrayId);
    }

    const hasFilament = !!loaded;
    // Every match path (cascade tiers + extruderTray) requires a
    // type-compatible tray, so anything loaded is a type match.
    const typeMatch = hasFilament || strictColorMismatch;
    // #2687: judge the colour on the tray we actually picked, never on which
    // branch found it. A requirement with no colour at all is not a mismatch —
    // the 3MF simply did not ask for one, and any loaded colour satisfies it.
    const colorMatch =
      hasFilament &&
      filamentColorMatches(req, loaded ?? {});

    // Status: match (type+colour), type_only (type ok, colour off), mismatch (type not found)
    const status: FilamentStatus = !hasFilament
      ? strictColorMismatch ? 'type_only' : 'mismatch'
      : colorMatch ? 'match' : 'type_only';

    return {
      ...req,
      loaded,
      hasFilament,
      typeMatch,
      colorMatch,
      status,
      isManual: false,
    };
  };

  const deferred: number[] = [];
  filamentReqs.filaments.forEach((req, i) => {
    if (results[i]) return;
    const available = availableFor(req);
    const good = goodMatch(req, available);
    if (good) results[i] = autoResult(req, good, available);
    else deferred.push(i);
  });
  deferred.forEach((i) => {
    const req = filamentReqs.filaments[i];
    const available = availableFor(req);
    results[i] = autoResult(req, fallbackMatch(req, available), available);
  });
  return results as FilamentComparison[];
}

/** C28: how close a tray's declared colour looks to the slot's, as the server ranks it. */
function trayColorQuality(req: FilamentRequirement, source: LoadedFilament): number {
  return colorQuality(
    normalizeColorForCompare(req.color) || undefined,
    normalizeColorForCompare(declaredColor(source)) || undefined,
  );
}

/** Complete assignment for routing-aware callers. A flexible channel must not
 * consume the only source of a constrained one. Profiles are vetoes under OFF,
 * never ranking tiers; the server remains authoritative for hardware checks. */
function buildPolicyComparison(
  requirements: FilamentRequirement[], loaded: LoadedFilament[], manual: Record<number, number>,
  fts: boolean, preferLowest: boolean,
): FilamentComparison[] {
  // The server's score (`filament_routing.resolve_filament_routing`): an exact colour, then
  // «lowest remaining first» by the remaining itself (equal spools are equals, never told
  // apart by their position), then the nearest colour (C28, #3917) – a whole number below
  // one unit of the rest – and the tray number last.
  const colorUnit = COLOR_QUALITY_MAX * requirements.length + 1;
  const score = (req: FilamentRequirement, source: LoadedFilament) =>
    ((normalizeColorForCompare(req.color) === normalizeColorForCompare(declaredColor(source)) ? 1 : 0) *
      (102 * requirements.length + 1) - (preferLowest ? remainSortKey(source) : 0)) * colorUnit +
    trayColorQuality(req, source);
  const candidates = requirements.map(req => loaded.filter(source =>
    (manual[req.slot_id] === undefined || manual[req.slot_id] === source.globalTrayId) &&
    (!fts || !source.isExternal) &&
    loadedFilamentMatches(req, source) && (req.nozzle_id == null || fts || source.extruderId === req.nozzle_id) &&
    (!req.strict_color_match || filamentColorMatches(req, source)),
  ).sort((a, b) => score(req, b) - score(req, a) || a.globalTrayId - b.globalTrayId));
  const order = requirements.map((_, i) => i).sort((a, b) => candidates[a].length - candidates[b].length || a - b);
  let best: Map<number, LoadedFilament> | undefined;
  let bestScore = -Infinity;
  const search = (depth: number, chosen: Map<number, LoadedFilament>, used: Set<number>, total: number) => {
    if (depth === order.length) {
      if (total > bestScore) { best = new Map(chosen); bestScore = total; }
      return;
    }
    const remaining = order.slice(depth);
    const available = remaining.map(i => candidates[i].filter(source => !used.has(source.globalTrayId)));
    if (available.some(rows => !rows.length) || new Set(available.flat().map(source => source.globalTrayId)).size < remaining.length) return;
    const ceiling = available.reduce((sum, rows, i) => sum + score(requirements[remaining[i]], rows[0]), total);
    if (ceiling <= bestScore) return;
    const i = order[depth];
    for (const source of available[0]) {
      chosen.set(i, source); used.add(source.globalTrayId);
      search(depth + 1, chosen, used, total + score(requirements[i], source));
      chosen.delete(i); used.delete(source.globalTrayId);
    }
  };
  search(0, new Map(), new Set(), 0);
  return requirements.map((req, i) => {
    // Preserve the visible manual selection even when invalid. It is not a
    // permission to print; the authoritative preview names its refusal.
    const source = manual[req.slot_id] !== undefined
      ? loaded.find(row => row.globalTrayId === manual[req.slot_id]) : best?.get(i);
    const blockedExternal = Boolean(fts && source?.isExternal);
    const typeMatch = !blockedExternal && (source ? loadedFilamentMatches(req, source) : loaded.some(row => loadedFilamentMatches(req, row) && !row.isExternal));
    const colorMatch = !!source && filamentColorMatches(req, source);
    const assigned = source && (!req.strict_color_match || colorMatch) ? source : undefined;
    return { ...req, loaded: assigned, hasFilament: !!assigned, typeMatch, colorMatch,
      status: !typeMatch ? 'mismatch' : colorMatch ? 'match' : 'type_only',
      isManual: manual[req.slot_id] !== undefined };
  });
}

/**
 * Build the AMS mapping array the print command expects from a comparison list.
 *
 * Format: position = `slot_id - 1` (0-indexed), value = global tray ID, or -1
 * for a slot with no tray. Returns `undefined` when there is nothing to map, so
 * callers can distinguish "no mapping" from "a mapping of nothing".
 */
export function buildAmsMapping(comparisons: FilamentComparison[]): number[] | undefined {
  if (comparisons.length === 0) return undefined;

  // Find the max slot_id to determine array size
  const maxSlotId = Math.max(...comparisons.map((f) => f.slot_id || 0));
  if (maxSlotId <= 0) return undefined;

  // Create array with -1 for all positions
  const mapping = new Array(maxSlotId).fill(-1);

  // Fill in tray IDs at correct positions (slot_id - 1)
  comparisons.forEach((f) => {
    if (f.slot_id && f.slot_id > 0) {
      mapping[f.slot_id - 1] = f.loaded?.globalTrayId ?? -1;
    }
  });

  return mapping;
}

export function useFilamentMapping(
  filamentReqs: FilamentRequirementsResponse | undefined,
  printerStatus: PrinterStatus | undefined,
  manualMappings: Record<number, number>,
  /** A person's names of the printer's external inputs (#3874), from `useExternalInputs`. */
  externalInputs?: ExternalInputSettings,
): UseFilamentMappingResult {
  const loadedFilaments = useLoadedFilaments(printerStatus, externalInputs);
  // Provisional display honours the preference too; the server preview adds
  // inventory weights and hardware policy before the dialog grants a verdict.
  const { data: settings } = useQuery({ queryKey: ['ui-preferences'], queryFn: api.getUiPreferences });
  const preferLowest = settings?.prefer_lowest_filament ?? true;

  // FTS routes any AMS slot to any extruder, so per-nozzle slot restriction
  // doesn't apply when it's installed (upstream #1162).
  const ftsActive = printerStatus?.fila_switch?.installed === true;
  const trayNow = printerStatus?.tray_now;

  const filamentComparison = useMemo(
    () => buildFilamentComparison(
      filamentReqs, loadedFilaments, manualMappings, ftsActive, trayNow, preferLowest, trayLayoutOf(printerStatus),
    ),
    [filamentReqs, loadedFilaments, manualMappings, ftsActive, trayNow, preferLowest, printerStatus]
  );

  // Build AMS mapping from matched filaments
  const amsMapping = useMemo(() => buildAmsMapping(filamentComparison), [filamentComparison]);

  const hasTypeMismatch = filamentComparison.some((f) => f.status === 'mismatch');
  const hasColorMismatch = filamentComparison.some((f) => f.status === 'type_only');

  return {
    loadedFilaments,
    filamentComparison,
    amsMapping,
    hasTypeMismatch,
    hasColorMismatch,
  };
}
