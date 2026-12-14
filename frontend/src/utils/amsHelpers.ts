/**
 * AMS (Automatic Material System) helper utilities for Bambu Lab printers.
 * These functions handle color normalization, slot labeling, and tray ID calculations
 * for AMS, AMS-HT, and external spool configurations.
 */
import {
  EXTERNAL_AMS_ID,
  NO_LAYOUT,
  amsTypeOf,
  externalLabel,
  externalPrintTool,
  externalTrayId,
  globalTrayId,
  isAmsHtId,
  isZmulti,
  layoutAmsType,
  namesLoadedSource,
  unitLetter,
  trayLayoutOf,
  unitName,
} from './trayIds';
import type { TrayLayout } from './trayIds';
import { parseUTCDate } from './date';

/**
 * Normalize color format from various sources.
 * API returns "RRGGBBAA" (8-char), 3MF uses "#RRGGBB" (7-char with hash).
 * This normalizes to "#RRGGBB" format.
 */
export function normalizeColor(color: string | null | undefined): string {
  if (!color) return '#808080';
  // Result is "#RRGGBB" for opaque colours and "#RRGGBBAA" when alpha < FF —
  // CSS accepts both forms on `fill` / `backgroundColor`, and preserving alpha
  // lets transparent filaments render translucent instead of collapsing to
  // solid black (#1545). Comparison helpers use normalizeColorForCompare which
  // still strips alpha, so type/colour matching is unaffected.
  const clean = color.replace('#', '');
  if (clean.length >= 8 && clean.substring(6, 8).toLowerCase() !== 'ff') {
    return `#${clean.substring(0, 8)}`;
  }
  return `#${clean.substring(0, 6)}`;
}

/**
 * Normalize color for comparison (case-insensitive, strip hash and alpha).
 */
export function normalizeColorForCompare(color: string | undefined): string {
  if (!color) return '';
  return color.replace('#', '').toLowerCase().substring(0, 6);
}

/**
 * Which side indicator, if any, belongs on an AMS card header.
 *
 * Three sources, in descending authority:
 *   1. A Filament Track Switch inlet binding — the AMS feeds both nozzles
 *      through the switch, so the inlet is the only meaningful label.
 *   2. A real extruder id from ams_extruder_map.
 *   3. The AMS unit id, as a last-resort guess for dual-nozzle printers that
 *      never reported a map. Suppressed when a switch is installed: every unit
 *      then reports extruder 0xE, so the guess would label AMS 0 "R" and AMS 1
 *      "L" from nothing but their unit numbers.
 */
export function amsSideBadge(
  amsId: number,
  amsExtruderMap: Record<string, number>,
  amsSwitchInlet: Record<string, 'A' | 'B'>,
  ftsInstalled: boolean,
  directRack = false,
): { kind: 'inlet'; inlet: 'A' | 'B' } | { kind: 'nozzle'; side: 'L' | 'R' } | null {
  // A direct-connected rack (H3C, P3C) is one toolhead: no unit sits on a side.
  if (directRack) return null;
  const inlet = amsSwitchInlet[String(amsId)];
  if (inlet) return { kind: 'inlet', inlet };

  const mapped = amsExtruderMap[String(amsId)];
  const extruderId =
    mapped !== undefined ? mapped : ftsInstalled ? undefined : isAmsHtId(amsId) ? localHtIndex(amsId) : amsId;
  if (extruderId === 1) return { kind: 'nozzle', side: 'L' };
  if (extruderId === 0) return { kind: 'nozzle', side: 'R' };
  return null;
}

/**
 * Whether a unit id names an AMS-HT: 128-135, as the printer numbers them.
 *
 * The id decides, never the number of trays a unit listed — a regular AMS can
 * report only some of its trays, and one that listed a single tray was drawn
 * as an AMS-HT (upstream cacaaf4da).
 */
export function isAmsHtUnit(amsId: number | string): boolean {
  const id = typeof amsId === 'string' ? parseInt(amsId, 10) : amsId;
  return isAmsHtId(id);
}

/** The AMS-HT's position among the HT units (128 -> 0): the guess an unmapped dual printer's badge falls back to. */
function localHtIndex(amsId: number): number {
  return unitLetter(amsId).charCodeAt(0) - 65;
}

/**
 * The tray reported for a slot of a regular AMS, by its tray id. An AMS can
 * report only some of its trays, and then a position in the list is not the
 * slot. Only when the ids do not tell the trays apart (a firmware that sends
 * none: they all read 0) does the position decide.
 */
export function trayForSlot<T extends { id: number }>(trays: T[], slotIdx: number): T | undefined {
  const idsUsable = new Set(trays.map(tray => tray.id)).size === trays.length;
  return idsUsable ? trays.find(tray => tray.id === slotIdx) : trays[slotIdx];
}

/**
 * Whether some spool of this AMS is threaded into the feed tube. The AMS turns
 * its spools together, so one loaded slot keeps it from rotating them while
 * drying (the firmware refuses with dry_sf_reason 3).
 *
 * Tray state 11 says loaded, but the slot the printer reports as loaded
 * (tray_now) counts too, and on a two-nozzle printer the slot each hotend is
 * fed from (extruder_slots) — tray_now names only the active nozzle's.
 */
export function amsHasLoadedTray(
  ams: { id: number; ams_type?: number | null; tray: { id: number; state?: number | null }[] } | undefined,
  trayNow: number | null | undefined,
  extruderSlots: Record<string, { ams_id: number | null; has_filament: boolean }> | null | undefined,
): boolean {
  if (!ams) return false;
  if (ams.tray.some(tray => tray.state === 11)) return true;
  if (trayNow != null && ams.tray.some(tray => globalTrayId(ams.id, tray.id, ams.ams_type) === trayNow)) return true;
  return Object.values(extruderSlots ?? {}).some(slot => slot.ams_id === ams.id && slot.has_filament);
}

/**
 * AMS unit label using the codebase convention: "AMS-A / AMS-B / ..." for
 * regular AMS, "HT-A / HT-B / ..." for an AMS-HT (unit ids 128-135). The unit
 * id decides — see `isAmsHtUnit`. The second argument is what callers used to
 * pass as the tray count; it no longer has a say and is kept only so they need
 * not change.
 */
export function getAmsLabel(amsId: number | string, _trayCount?: number, amsType?: number | null): string {
  const id = typeof amsId === 'string' ? parseInt(amsId, 10) : amsId;
  const safeId = isNaN(id) ? 0 : id;
  if (safeId === 255) return 'External';
  // A2L "AMS Lite": the backend normalises its physical unit id 16 to 6 at
  // ingest (see bambu_mqtt.normalize_am_unit_id). No regular AMS uses id 6, so
  // this is a safe, self-scoping label for the Lite's 4-slot unit.
  if (safeId === 6) return 'AMS Lite';
  // AMS-A.., HT-A.., AMS-3H / AMS-3P (utils/trayIds.unitName).
  return unitName(safeId, amsType);
}

/**
 * Filament type equivalence groups.
 * Types within the same group are interchangeable on the printer side
 * (e.g., Bambu Lab firmware treats PA-CF and PA12-CF as compatible).
 */
const FILAMENT_TYPE_GROUPS: string[][] = [
  ['PA-CF', 'PA12-CF', 'PAHT-CF'],
];

const _equivalenceMap: Record<string, string> = {};
for (const group of FILAMENT_TYPE_GROUPS) {
  const canonical = group[0];
  for (const t of group) {
    _equivalenceMap[t.toUpperCase()] = canonical.toUpperCase();
  }
}

/**
 * Get the canonical filament type for equivalence matching.
 * Types in the same group (e.g., PA-CF / PA12-CF / PAHT-CF) return the same canonical type.
 */
export function canonicalFilamentType(type: string | undefined): string {
  if (!type) return '';
  const upper = type.toUpperCase();
  return _equivalenceMap[upper] ?? upper;
}

/**
 * Check if two filament types are compatible (same type or same equivalence group).
 */
export function filamentTypesCompatible(a: string | undefined, b: string | undefined): boolean {
  return canonicalFilamentType(a) === canonicalFilamentType(b);
}

/** The subset of a sliced-filament requirement which affects slot eligibility. */
export interface FilamentMatchRequirement {
  type?: string;
  color?: string;
  tray_info_idx?: string;
  /**
   * The operator allowed a base-material match, so the profile id plays no
   * part — neither as an eligibility condition nor as a selection priority.
   * Mutually exclusive with `strict_profile_match`, which the routing policy
   * sets instead when the option is off.
   */
  ignore_profile?: boolean;
  strict_profile_match?: boolean;
  strict_color_match?: boolean;
}

/**
 * Check the material/profile portion of a loaded-slot match.
 *
 * The relaxation is the CALLER's `ignore_profile`, never a family-derived
 * material: a requirement carries the material its own file declares, and
 * allowing a base-material match only stops the profile id being asked about
 * (the routing policy then sets neither `strict_profile_match` nor a substitute
 * `type`). Until then, two known, different profile ids must not be silently
 * treated as interchangeable — the backend refuses that pairing as
 * `variant_mismatch` whether or not it resolved the profile's family, so this
 * must too, or the dialog reports a job as ready that the printer turns down.
 */
export function filamentRequirementMatches(
  req: FilamentMatchRequirement,
  loaded: { type?: string; trayInfoIdx?: string; advertisedTrayInfoIdx?: string },
): boolean {
  const profile = declaredTrayInfoIdx(loaded);
  return filamentTypesCompatible(loaded.type, req.type) && !(
    // ⚠️ `ignore_profile` first, and structurally rather than by convention:
    // the two flags are answers to the same question and the caller that sets
    // both must not get a profile veto it has just been told to drop.
    !req.ignore_profile &&
    req.strict_profile_match &&
    req.tray_info_idx &&
    profile &&
    req.tray_info_idx !== profile
  );
}

/**
 * What a STRICT check reads on a tray: what the operator declared to the AMS
 * (backup-compatibility emulation), else the spool. The owner's rule
 * (2026-09-30): a backup group deliberately built from leftovers outranks the
 * «exact colour» box and the strict profile, so both — and colour ranking —
 * are judged by the declaration. Base material is always the spool's.
 * Mirrors `FeedSource.rule_color` / `rule_variant` on the server.
 */
export function declaredColor(loaded: { color?: string; advertisedColor?: string }): string | undefined {
  return loaded.advertisedColor || loaded.color;
}

export function declaredTrayInfoIdx(
  loaded: { trayInfoIdx?: string; advertisedTrayInfoIdx?: string },
): string | undefined {
  return loaded.advertisedTrayInfoIdx || loaded.trayInfoIdx;
}

/**
 * Compare the requested colour with a loaded slot. Strict colour policy is
 * exact after normalisation, against the declared colour; the ordinary
 * matcher reads the spool and may still use its visual similarity fallback.
 */
export function filamentColorMatches(
  req: Pick<FilamentMatchRequirement, 'color' | 'strict_color_match'>,
  loaded: { color?: string; advertisedColor?: string },
): boolean {
  const required = normalizeColorForCompare(req.color);
  if (!required) return true;
  if (req.strict_color_match) return normalizeColorForCompare(declaredColor(loaded)) === required;
  const actual = normalizeColorForCompare(loaded.color);
  return actual === required || colorsAreSimilar(actual, required);
}

/**
 * Check if two colors are visually similar within a threshold.
 * Uses RGB component comparison with configurable tolerance.
 * @param color1 - First hex color
 * @param color2 - Second hex color
 * @param threshold - Maximum difference per RGB component (default: 40)
 */
export function colorsAreSimilar(
  color1: string | undefined,
  color2: string | undefined,
  threshold = 40
): boolean {
  const hex1 = normalizeColorForCompare(color1);
  const hex2 = normalizeColorForCompare(color2);
  if (!hex1 || !hex2 || hex1.length < 6 || hex2.length < 6) return false;

  const r1 = parseInt(hex1.substring(0, 2), 16);
  const g1 = parseInt(hex1.substring(2, 4), 16);
  const b1 = parseInt(hex1.substring(4, 6), 16);
  const r2 = parseInt(hex2.substring(0, 2), 16);
  const g2 = parseInt(hex2.substring(2, 4), 16);
  const b2 = parseInt(hex2.substring(4, 6), 16);

  return (
    Math.abs(r1 - r2) <= threshold &&
    Math.abs(g1 - g2) <= threshold &&
    Math.abs(b1 - b2) <= threshold
  );
}

/**
 * Format slot label for display in the UI.
 * @param amsId - AMS unit ID (0-3 for regular AMS, 128+ for AMS-HT)
 * @param trayId - Tray/slot ID within the AMS unit (0-3)
 * @param isHt - Whether this is an AMS-HT unit (single tray)
 * @param isExternal - Whether this is the external spool holder
 */
export function formatSlotLabel(
  amsId: number,
  trayId: number,
  isHt: boolean,
  isExternal: boolean,
  amsType?: number | null,
): string {
  // A direct rack's PrintTool inputs (stored index 2..8) are Ext-n; the 0/1 holders stay "Ext".
  if (isExternal) return trayId >= 2 && trayId <= 8 ? externalLabel(externalTrayId(trayId)) : 'Ext';
  // A rack AMS (AMS 3H / 3P): its short name and the slot, 3H-1..
  if (isZmulti(amsTypeOf(amsId, amsType))) return `${unitName(amsId, amsType).replace('AMS-', '')}-${trayId + 1}`;
  // Convert AMS ID to letter (A, B, C, D); AMS-HT uses IDs starting at 128
  const letter = unitLetter(amsId);
  if (isHt) return `HT-${letter}`;
  return `${letter}${trayId + 1}`;
}

/**
 * Classify an AMS slot that has no configured filament type.
 *
 * A slot with no ``tray_type`` used to render identically to a truly empty slot,
 * so a spool that was physically loaded but never had its filament type set
 * looked empty (#1694). This distinguishes the two:
 *   - configured slot (tray_type set)  → null
 *   - `exists` (firmware tray_exist_bits) when present — authoritative
 *   - else the firmware tray state (9 = empty, 10 = present-but-not-fed):
 *     state 9 or 10 → 'physical' (render "-"/Empty), otherwise 'reset'
 *     (render "?", amber accent)
 *
 * `exists` is firmware's authoritative presence signal (what BambuStudio uses):
 * a non-RFID spool the standard AMS can't identify is physically present
 * (exists === true) but carries an empty tray_type and state=9 — structurally
 * identical to a truly empty slot — so without the bitmask it rendered "Empty"
 * where Studio correctly shows "?" (upstream #2527). AMS-HT and missing-bitmask
 * paths keep the old state heuristic.
 *
 * The 'reset' bucket also covers the "no firmware state available" case: without
 * proof the slot is physically empty we err toward "?" rather than silently "-".
 */
export function getEmptySlotKind(
  tray: { tray_type?: string | null; state?: number | null; exists?: boolean | null } | undefined
): 'physical' | 'reset' | null {
  if (tray?.tray_type) return null;
  if (tray?.exists === true) return 'reset';
  if (tray?.exists === false) return 'physical';
  const state = tray?.state ?? null;
  return state === 9 || state === 10 ? 'physical' : 'reset';
}

/**
 * Resolve the installed nozzle diameter feeding a given AMS unit, so the
 * Configure-AMS-Slot picker filters filament presets by the nozzle actually on
 * the machine instead of assuming 0.4mm (upstream #1899).
 *
 * On dual-nozzle printers (H2D) each AMS is bound to one extruder via
 * `ams_extruder_map` (amsId → extruder index, 0=right, 1=left), so we read that
 * nozzle's diameter. Single-nozzle printers have no map entry and fall back to
 * the primary nozzle (index 0). Returns undefined when the printer hasn't
 * reported nozzle hardware yet, letting the caller keep its own default.
 * Diameter is the bare decimal string the status carries, e.g. "0.4" / "0.6".
 *
 * `extruderId`, when the caller knows it, wins over the map — the external
 * holder has no map entry and names its side itself (Ext-L = extruder 1).
 */
export function resolveSlotNozzleDiameter(
  status: SlotNozzleStatus | null | undefined,
  amsId: number,
  extruderId?: number,
  slotId?: number,
): string | undefined {
  return slotNozzle(status, amsId, extruderId, slotId)?.nozzle_diameter || undefined;
}

/**
 * The flow type ("standard" / "high_flow" / …) of the nozzle an AMS slot
 * feeds — the same nozzle `resolveSlotNozzleDiameter` answers for. BambuStudio
 * offers a slot only the K profiles of that flow type. Undefined when the
 * printer reports no flow class: X1C / P1 / A1 name the nozzle by material.
 */
export function resolveSlotNozzleFlow(
  status: SlotNozzleStatus | null | undefined,
  amsId: number,
  extruderId?: number,
  slotId?: number,
): string | undefined {
  return slotNozzle(status, amsId, extruderId, slotId)?.nozzle_flow || undefined;
}

type SlotNozzleStatus = {
  nozzles?: { nozzle_diameter?: string; nozzle_flow?: string }[];
  ams_extruder_map?: Record<string, number>;
  direct_rack?: boolean;
  ams?: { id: number | string; ams_type?: number | null }[] | null;
  nozzle_rack?: { addr_id?: number | null; nozzle_type?: string; nozzle_diameter?: string; bind_ams?: number[] | null }[];
};

// A nozzle type code's flow by its first two letters (Bambu Studio's `_generate_nozzle_id` letters;
// the K-profile twin is `components/spool-form/utils.NOZZLE_PREFIX_TO_FLOW`).
const NOZZLE_TYPE_FLOW: Record<string, string> = {
  HS: 'standard',
  HH: 'high_flow',
  HU: 'tpu_high_flow',
  HB: 'e3d_high_flow',
  HT: 'tpu285',
};

/**
 * The hotend a direct rack's slot feeds (backend `utils/slot_nozzle`): rack AMS slot k → dock k,
 * an input → its PrintTool's dock, a sub-AMS tray → the hotend whose `bind_ams` lists its unit.
 * Its diameter and its flow (read off its type code), or undefined when no hotend reaches it.
 */
function rackSlotNozzle(status: SlotNozzleStatus, amsId: number, slotId?: number) {
  const layout = trayLayoutOf({ ams: status.ams ?? [], direct_rack: true });
  let addr: number | undefined;
  if (amsId === EXTERNAL_AMS_ID && slotId !== undefined) addr = externalPrintTool(externalTrayId(slotId)) - 1;
  else if (isZmulti(layoutAmsType(layout, amsId))) addr = slotId;
  const rack = status.nozzle_rack ?? [];
  const entry = addr !== undefined
    ? rack.find(n => n.addr_id === addr)
    : rack.find(n => (n.bind_ams ?? []).includes(amsId));
  if (!entry || !entry.nozzle_diameter) return undefined;
  return { nozzle_diameter: entry.nozzle_diameter, nozzle_flow: NOZZLE_TYPE_FLOW[(entry.nozzle_type ?? '').slice(0, 2)] };
}

function slotNozzle(status: SlotNozzleStatus | null | undefined, amsId: number, extruderId?: number, slotId?: number) {
  // A direct rack's slot feeds a PrintTool, not "the main nozzle": its own hotend,
  // never the mounted one's (backend utils/slot_nozzle).
  if (status?.direct_rack) return rackSlotNozzle(status, amsId, slotId);
  const nozzles = status?.nozzles;
  if (!nozzles || nozzles.length === 0) return undefined;
  const extruderIdx = extruderId ?? status?.ams_extruder_map?.[String(amsId)] ?? 0;
  // A hotend that has not reported yet falls back to the main one — for the
  // diameter and the flow alike, both describe one nozzle.
  return nozzles[extruderIdx]?.nozzle_diameter ? nozzles[extruderIdx] : nozzles[0];
}

/**
 * Calculate global tray ID for MQTT command.
 * Used in the ams_mapping array sent to the printer.
 * @param amsId - AMS unit ID (0-3 for regular AMS, 128+ for AMS-HT)
 * @param trayId - Tray/slot ID within the AMS unit
 * @param isExternal - Whether this is the external spool holder
 * @returns Global tray ID (0-15 for AMS, 128+ for AMS-HT, 254 for external)
 */
export function getGlobalTrayId(
  amsId: number,
  trayId: number,
  isExternal: boolean,
  amsType?: number | null,
): number {
  // utils/trayIds: an external input its own id (stored index 0/1 -> 254/255,
  // 2..8 -> 247..253), an AMS-HT its unit id, a rack AMS 28+ / 37+, else ams*4+slot.
  if (isExternal) return externalTrayId(trayId);
  return globalTrayId(amsId, trayId, amsType);
}

/**
 * Get fill bar color based on spool fill level.
 * Matches PrintersPage thresholds and Bambu Lab brand green.
 */
export function getFillBarColor(fillLevel: number): string {
  if (fillLevel > 50) return '#00ae42'; // Green - good
  if (fillLevel >= 15) return '#f59e0b'; // Amber - warning (<= 50%)
  return '#ef4444'; // Red - critical (< 15%)
}

/**
 * Calculate fill level from Spoolman weight data.
 * Used as the first source in the Spoolman → Inventory → AMS fill chain.
 */
export function getSpoolmanFillLevel(
  linkedSpool: { remaining_weight: number | null; filament_weight: number | null } | undefined
): number | null {
  if (!linkedSpool?.remaining_weight || !linkedSpool?.filament_weight
      || linkedSpool.filament_weight <= 0) return null;
  return Math.min(100, Math.round(
    (linkedSpool.remaining_weight / linkedSpool.filament_weight) * 100
  ));
}

function toFixedHex(value: number, width: number): string {
  const safe = Number.isFinite(value) ? Math.max(0, Math.trunc(value)) : 0;
  return safe.toString(16).toUpperCase().padStart(width, '0').slice(-width);
}

// 32-bit FNV-1a hash -> 8-char hex (stable for alphanumeric serials)
function hashSerialToHex32(serial: string): string {
  const input = (serial || '').trim().toUpperCase();
  let hash = 0x811c9dc5;
  for (let i = 0; i < input.length; i++) {
    hash ^= input.charCodeAt(i);
    hash = Math.imul(hash, 0x01000193);
  }
  return (hash >>> 0).toString(16).toUpperCase().padStart(8, '0');
}

/**
 * Generate a stable fallback spool tag for slots without RFID identifiers.
 * Returns a 16-char hex string derived from the printer serial + slot position.
 */
export function getFallbackSpoolTag(printerSerial: string, amsId: number, trayId: number): string {
  return `${hashSerialToHex32(printerSerial)}${toFixedHex(amsId, 4)}${toFixedHex(trayId, 4)}`;
}

/**
 * Check if a scheduled time is a placeholder far-future date.
 * Placeholder dates (more than 6 months out) are treated as ASAP.
 */
export function isPlaceholderDate(scheduledTime: string | null | undefined): boolean {
  if (!scheduledTime) return false;
  const sixMonthsFromNow = Date.now() + 180 * 24 * 60 * 60 * 1000;
  return (parseUTCDate(scheduledTime)?.getTime() ?? 0) > sixMonthsFromNow;
}

/**
 * Sort key for the "prefer lowest remaining filament" setting.
 *
 * Ascending by remaining percentage, with unknown (``-1`` / absent — no RFID,
 * calibration off) pushed past the 0-100 range so it is only chosen when
 * nothing measurable qualifies — the same ``101`` sentinel, for the same
 * reason, as the remain component of the backend's
 * ``print_scheduler._prefer_lowest_sort_key`` (imported by
 * ``filament_preflight``). ⚠️ That key is a THREE-part tuple and this is only
 * its middle: the backend tiers inventory-tracked spools ahead of MQTT-only
 * ones and breaks the last tie by slot position, neither of which the dialog
 * knows. So the orders agree on what this function decides and the backend may
 * still refine further — it must never CONTRADICT it. The two are asked at
 * different moments: the backend when routing picks the tray a channel is
 * actually fed from, the frontend when the Print dialog RANKS the candidates
 * it offers. An ordinary add no longer pins a mapping at all, so the dialog's
 * answer has to be the one the printer would reach on its own.
 */
export function remainSortKey(f: { remain?: number }): number {
  const r = f.remain ?? -1;
  return r >= 0 ? r : 101;
}

/**
 * Sort candidates so the emptiest spool wins, WITHOUT disturbing match
 * precedence: callers scan the sorted list once per tier (exact colour →
 * similar → type-only), so this only ever breaks ties inside a tier and can
 * never promote a worse-matching spool over a better one.
 */
export function sortByRemainAscending<T extends { remain?: number }>(items: T[]): T[] {
  return [...items].sort((a, b) => remainSortKey(a) - remainSortKey(b));
}

/**
 * Auto-match a filament requirement to a loaded filament, respecting nozzle constraints.
 * Used by both single-printer (FilamentMapping) and multi-printer (InlineMappingEditor) paths.
 *
 * ``preferLowest`` mirrors the ``prefer_lowest_filament`` setting. It matters
 * here because the dispatcher will NOT re-derive a mapping the Print dialog
 * already pinned — a stored mapping is consumed as it stands by the routing
 * plan and its preflight — so if this function ignores the setting, the setting
 * is simply ignored on the whole Print → pick printer → Add to queue path.
 */
export function autoMatchFilament(
  req: FilamentMatchRequirement & { nozzle_id?: number | null },
  loadedFilaments: {
    globalTrayId: number;
    type?: string;
    color?: string;
    trayInfoIdx?: string;
    extruderId?: number;
    remain?: number;
    advertisedColor?: string;
    advertisedTrayInfoIdx?: string;
  }[],
  usedTrayIds: Set<number>,
  preferredTrayId?: number | null,
  preferLowest = false,
): typeof loadedFilaments[number] | undefined {
  const byNozzle = filterFilamentsByNozzle(loadedFilaments, req.nozzle_id);
  const nozzleFilaments = preferLowest ? sortByRemainAscending(byNozzle) : byNozzle;

  // One-colour print: prefer the spool already loaded in the extruder
  // (tray_now) over an AMS swap. Type still gates. See matchLoadedExtruderTray.
  if (preferredTrayId != null) {
    const extruderTray = matchLoadedExtruderTray(
      req,
      nozzleFilaments.filter((f) => !usedTrayIds.has(f.globalTrayId)),
      preferredTrayId,
    );
    if (extruderTray && filamentColorMatches(req, extruderTray)) return extruderTray;
  }

  const exactMatch = nozzleFilaments.find(
    (f) =>
      !usedTrayIds.has(f.globalTrayId) &&
      filamentRequirementMatches(req, f) &&
      // В1 (owner, 2026-09-30): a colour declared for AMS backup ranks as exact.
      normalizeColorForCompare(declaredColor(f)) === normalizeColorForCompare(req.color)
  );
  // ⚠️ `reduce`, not `find`: among the spools the tolerance admits, take the
  // one that LOOKS closest rather than the one that happens to sit first. The
  // scheduler does the same, and the two must agree or this dialog promises a
  // spool the dispatch would not pick.
  const similarMatch = exactMatch || req.strict_color_match
    ? undefined
    : nozzleFilaments
        .filter(
          (f) =>
            !usedTrayIds.has(f.globalTrayId) &&
            filamentRequirementMatches(req, f) &&
            filamentColorMatches(req, f)
        )
        .reduce<typeof loadedFilaments[number] | undefined>(
          (best, f) => nearerColour(best, f, req.color),
          undefined
        );
  const typeOnlyMatch = req.strict_color_match
    ? undefined
    : exactMatch || similarMatch
      ? undefined
      : nozzleFilaments.find(
          (f) => !usedTrayIds.has(f.globalTrayId) && filamentRequirementMatches(req, f)
        );
  return exactMatch ?? similarMatch ?? typeOnlyMatch;
}

/**
 * For a single-filament (one-colour) print, return the spool currently
 * loaded into the extruder (`tray_now`) when it is among the available
 * candidates and type-compatible with the requirement.
 *
 * Rationale: for a one-colour job the operator treats colour as cosmetic
 * and would rather print from whatever spool is already loaded than trigger
 * an AMS swap. Callers use this ahead of the colour-match cascade so the
 * auto-mapping defaults to the loaded slot instead of slot 0. Type still
 * gates — a PETG job won't match a PLA loaded slot, and the caller then
 * falls back to normal type/colour matching.
 *
 * `candidates` must already be filtered to free + correct-nozzle trays.
 * `trayNow` 255 is the Bambu sentinel for "nothing loaded" and is ignored.
 */
export function matchLoadedExtruderTray<T extends { globalTrayId: number; type?: string; trayInfoIdx?: string }>(
  req: FilamentMatchRequirement,
  candidates: T[],
  trayNow: number | null | undefined,
  layout: TrayLayout = NO_LAYOUT,
): T | undefined {
  // 255 is "nothing loaded" — except a direct rack's PrintTool 1 input (utils/trayIds).
  if (trayNow == null || !namesLoadedSource(layout, trayNow)) return undefined;
  return candidates.find(
    (f) => f.globalTrayId === trayNow && filamentRequirementMatches(req, f),
  );
}

/**
 * Filter loaded filaments to those valid for a given nozzle requirement.
 * For single-nozzle printers (nozzle_id is null/undefined), returns all filaments.
 */
export function filterFilamentsByNozzle<T extends { extruderId?: number }>(
  loadedFilaments: T[],
  nozzleId: number | undefined | null,
): T[] {
  return loadedFilaments.filter(
    (f) => nozzleId == null || f.extruderId === nozzleId
  );
}

/**
 * List the distinct nozzle diameters the printer actually reports (#2618).
 *
 * Mirrors the backend `print_scheduler._installed_nozzle_diameters`: reads each
 * `status.nozzles[].nozzle_diameter`, skips the empty-string / non-positive
 * defaults that fill a NozzleInfo before MQTT has said anything, and dedupes
 * (two 0.4 hotends are one diameter to ask about).
 *
 * Returns e.g. `['0.4']` or `['0.4', '0.6']`. An **empty array means "the
 * printer has not told us its nozzle hardware"** — not "no nozzles". Callers
 * that fetch per-diameter must fall back to their own default, exactly as the
 * backend treats unknown as unknown rather than as a mismatch.
 *
 * Keeps the bare decimal string the status carries, so it can go straight into
 * `getKProfiles` without a round trip through Number.
 */
export function installedNozzleDiameters(
  status: { nozzles?: { nozzle_diameter?: string }[] } | null | undefined,
): string[] {
  const seen = new Set<string>();
  const result: string[] = [];
  for (const nozzle of status?.nozzles ?? []) {
    const raw = (nozzle?.nozzle_diameter ?? '').trim();
    if (!raw || !(parseFloat(raw) > 0) || seen.has(raw)) continue;
    seen.add(raw);
    result.push(raw);
  }
  return result;
}

/**
 * Detect Bambu Lab RFID-tagged spool by tray_uuid (32 hex) or tag_uid (16 hex).
 *
 * Permissive zero-string check: any non-zero non-empty value returns true. The
 * function exists to suppress assign/unassign actions on RFID-managed slots
 * whose state is owned by the printer firmware — manual changes there would be
 * overwritten on the next RFID re-read (eye → pen icon in BambuStudio).
 */
export function isBambuLabSpool(tray: {
  tray_uuid?: string | null;
  tag_uid?: string | null;
} | null | undefined): boolean {
  if (!tray) return false;
  if (tray.tray_uuid && tray.tray_uuid !== '00000000000000000000000000000000') return true;
  if (tray.tag_uid && tray.tag_uid !== '0000000000000000') return true;
  return false;
}

export interface AmsTrayLike {
  id: number;
  tray_type: string | null | undefined;
  tray_sub_brands: string | null | undefined;
  tray_color: string | null | undefined;
  tray_info_idx: string | null | undefined;
}

export interface AmsUnitLike {
  id: number;
  tray: AmsTrayLike[];
}

/**
 * One row in the AMS Backup modal: a group of slots that back each other up
 * (length >= 2), or a single non-empty slot with no peer (length === 1).
 */
export interface BackupGroup {
  /** Stable key — same across renders for the same material+extruder. */
  key: string;
  /** Bambu preset ID (tray_info_idx) when matched on preset; null otherwise. */
  presetId: string | null;
  /** 0 = right / single, 1 = left. Scoping field for dual-nozzle. */
  extruder: number;
  /** Display name from the first slot's tray_sub_brands (or tray_type). */
  displayName: string;
  /** Tray colour from the first slot, for the swatch in the modal. */
  trayColor: string | null;
  /** Member slots, in (ams_id, slot_idx) order. */
  members: Array<{ amsId: number; slotIdx: number; globalTrayId: number }>;
}

/**
 * Canonicalise a hex colour for identity comparison. Mirrors the backend
 * `_normalize_color_for_id`. Strips the leading `#`, uppercases, and drops
 * the alpha channel when 8 chars long so `1A1A1AFF` matches `1A1A1A`.
 */
function normalizeColorForId(raw: string | null | undefined): string {
  let s = (raw || '').trim().replace(/^#/, '').toUpperCase();
  if (s.length === 8) s = s.slice(0, 6);
  return s;
}

/**
 * Compute a local fallback estimate for the AMS Backup modal (#1762).
 *
 * Strict identity rule (mirrors backend `_material_identity_internal` /
 * `_material_identity_spoolman`): slots pair ONLY when they share the same
 * Bambu preset ID (`tray_info_idx`, e.g. "GFA00") AND the same colour. The
 * preset identifies the filament profile (PETG HF, PLA Basic, etc.); the
 * colour pins the variant — three PETG HF spools in different colours
 * absolutely don't back each other up. User-tagged spools without a preset
 * never pair — Bambu's firmware backup logic relies on the preset, and
 * pairing on cosmetic name/colour match alone would let two visually-
 * identical but materially-different spools be treated as backups.
 *
 * Empty slots are skipped entirely. Every non-empty slot is returned — slots
 * without a peer come back as 1-member entries so the modal can list them as
 * "Slots without a backup peer".
 *
 * On dual-extruder printers (H2D / H2C / X2D), pairs are scoped per extruder
 * side — the firmware can't cross extruders even with the global backup bit
 * set.
 *
 * Deliberately LIVE fields: this reconstructs what the FIRMWARE groups, and the
 * firmware sees the advertised profile, not tray.actual.
 */
export function computeBackupGroups(
  amsUnits: AmsUnitLike[] | undefined,
  amsExtruderMap: Record<string, number> | undefined,
  isDualNozzle: boolean,
): BackupGroup[] {
  if (!amsUnits || amsUnits.length === 0) return [];

  // Defensive dedup: ``status.ams`` is expected to be unique by `ams.id`, but
  // observed in the wild to occasionally contain duplicate entries (e.g. on
  // VP-aggregated switch printers or during MQTT partial-update merges). A
  // duplicate would surface as "AMS-A slot 1" rendered twice with different
  // materials, which is impossible physically and visually broken. First
  // occurrence per `ams.id` wins.
  const seenIds = new Set<number>();
  const uniqueAms: AmsUnitLike[] = [];
  for (const ams of amsUnits) {
    if (seenIds.has(ams.id)) continue;
    seenIds.add(ams.id);
    uniqueAms.push(ams);
  }

  const byKey = new Map<string, BackupGroup>();

  for (const ams of uniqueAms) {
    const extruder = isDualNozzle ? Number(amsExtruderMap?.[String(ams.id)] ?? 0) : 0;
    ams.tray.forEach((tray, slotIdx) => {
      if (!tray?.tray_type) return; // empty slot
      const preset = (tray.tray_info_idx || '').trim();
      const globalTrayId = getGlobalTrayId(ams.id, slotIdx, false);
      const member = { amsId: ams.id, slotIdx, globalTrayId };

      let key: string;
      let presetId: string | null;
      if (preset) {
        // Same Bambu profile is necessary but NOT sufficient — different colours
        // of the same PETG HF profile can't back each other up. Bake the colour
        // into the identity key, normalised to strip alpha and case.
        const color = normalizeColorForId(tray.tray_color);
        key = `preset:${preset}|color:${color}#${extruder}`;
        presetId = preset;
      } else {
        // No preset → never group with anything else. Unique-per-slot key.
        key = `unmatched:${ams.id}:${slotIdx}#${extruder}`;
        presetId = null;
      }

      const existing = byKey.get(key);
      if (existing) {
        existing.members.push(member);
      } else {
        byKey.set(key, {
          key,
          presetId,
          extruder,
          displayName: tray.tray_sub_brands || tray.tray_type || '',
          trayColor: tray.tray_color ?? null,
          members: [member],
        });
      }
    });
  }

  // Stable sort: extruder first (so the modal can section per side on
  // dual-nozzle), then pairs before lone slots, then by name, then by first
  // member's global tray id for deterministic rendering.
  return Array.from(byKey.values()).sort((a, b) => {
    if (a.extruder !== b.extruder) return a.extruder - b.extruder;
    const aLone = a.members.length === 1 ? 1 : 0;
    const bLone = b.members.length === 1 ? 1 : 0;
    if (aLone !== bLone) return aLone - bLone;
    if (a.displayName !== b.displayName) return a.displayName.localeCompare(b.displayName);
    return a.members[0].globalTrayId - b.members[0].globalTrayId;
  });
}

export interface BackupGroupsResolution {
  groups: BackupGroup[];
  /** True when at least one present extruder lacks a firmware ``filam_bak`` report. */
  usesFallback: boolean;
}

/**
 * Prefer the printer's ``filam_bak`` membership over our material heuristic.
 *
 * The protocol uses global tray ids, so this reconciles those ids with the
 * current AMS payload only for labels/colour. An explicit empty array for an
 * extruder is authoritative: do not silently invent a pair for it. The local
 * identity calculation fills in only extruders the firmware did not report.
 *
 * Deliberately LIVE fields, the same note ``computeBackupGroups`` carries: the
 * label and colour of a reported group describe what the FIRMWARE grouped, and
 * the firmware sees the advertised profile, not ``tray.actual``.
 */
export function resolveBackupGroups(
  amsUnits: AmsUnitLike[] | undefined,
  amsExtruderMap: Record<string, number> | undefined,
  isDualNozzle: boolean,
  firmwareGroups: Record<string, number[][]> | null | undefined,
  // A direct rack (H3C, P3C): the firmware's own groups only. Matching trays by
  // profile there would pair trays of different PrintTools — another hotend each.
  firmwareOnly = false,
): BackupGroupsResolution {
  if (!amsUnits || amsUnits.length === 0) return { groups: [], usesFallback: false };

  const slotByGlobalId = new Map<number, {
    member: BackupGroup['members'][number];
    tray: AmsTrayLike;
  }>();
  const activeExtruders = new Set<number>();
  const seenAmsIds = new Set<number>();
  for (const ams of amsUnits) {
    if (seenAmsIds.has(ams.id)) continue;
    seenAmsIds.add(ams.id);
    const extruder = isDualNozzle ? Number(amsExtruderMap?.[String(ams.id)] ?? 0) : 0;
    activeExtruders.add(extruder);
    ams.tray.forEach((tray, slotIdx) => {
      slotByGlobalId.set(getGlobalTrayId(ams.id, slotIdx, false), {
        member: { amsId: ams.id, slotIdx, globalTrayId: getGlobalTrayId(ams.id, slotIdx, false) },
        tray,
      });
    });
  }

  const authoritativeExtruders = new Set<number>();
  const reported: BackupGroup[] = [];
  if (firmwareGroups) {
    for (const [rawExtruder, rawGroups] of Object.entries(firmwareGroups)) {
      const extruder = Number(rawExtruder);
      if (!Number.isInteger(extruder) || !Array.isArray(rawGroups)) continue;
      authoritativeExtruders.add(extruder);
      rawGroups.forEach((rawGroup, groupIndex) => {
        if (!Array.isArray(rawGroup)) return;
        const seenTrayIds = new Set<number>();
        const slots: Array<NonNullable<ReturnType<typeof slotByGlobalId.get>>> = [];
        for (const trayId of rawGroup) {
          if (!Number.isInteger(trayId) || seenTrayIds.has(trayId)) continue;
          seenTrayIds.add(trayId);
          const slot = slotByGlobalId.get(trayId);
          if (slot) slots.push(slot);
        }
        if (slots.length === 0) return;
        const first = slots[0];
        reported.push({
          key: `firmware:${extruder}:${groupIndex}:${slots.map((slot) => slot.member.globalTrayId).join(',')}`,
          presetId: first.tray.tray_info_idx || null,
          extruder,
          displayName: first.tray.tray_sub_brands || first.tray.tray_type || '',
          trayColor: first.tray.tray_color || null,
          members: slots.map((slot) => slot.member),
        });
      });
    }
  }

  const fallback = firmwareOnly ? [] : computeBackupGroups(amsUnits, amsExtruderMap, isDualNozzle)
    .filter((group) => !authoritativeExtruders.has(group.extruder));
  const groups = [...reported, ...fallback].sort((a, b) => {
    if (a.extruder !== b.extruder) return a.extruder - b.extruder;
    if (a.members.length !== b.members.length) return b.members.length - a.members.length;
    return a.members[0].globalTrayId - b.members[0].globalTrayId;
  });
  return {
    groups,
    usesFallback: !firmwareOnly && [...activeExtruders].some((extruder) => !authoritativeExtruders.has(extruder)),
  };
}

// --- Perceptual colour difference (CIEDE2000) --------------------------------
//
// Ranking spools by RGB distance rates a colour by how far apart the numbers
// are, which is not how far apart they look: RGB overweights blue badly, so a
// required green could take a purple over a green that was numerically further
// away. CIEDE2000 is the CIE's perceptual metric, and small differences — which
// is all this ever sees, since candidates are already inside a narrow tolerance
// — are exactly the regime its predecessors handle worst.
//
// ⚠️ The frontend is the only consumer of this metric: nothing on the server
// ranks colours perceptually any more, and the backend copy it was once
// written to mirror has been deleted along with its last caller. There is no
// second answer left to disagree with, so this file is the definition.

const D65_WHITE: readonly [number, number, number] = [0.95047, 1.0, 1.08883];
const LAB_DELTA = 6 / 29;

/** Convert `RRGGBB(AA)` to CIE L*a*b* under D65, or null if unusable. */
function hexToLab(hexColor: string | undefined): [number, number, number] | null {
  const cleaned = (hexColor ?? '').replace('#', '').trim().toLowerCase();
  if (cleaned.length < 6) return null;
  const channels: number[] = [];
  for (const i of [0, 2, 4]) {
    const value = parseInt(cleaned.substring(i, i + 2), 16);
    if (Number.isNaN(value)) return null;
    channels.push(value / 255);
  }

  // sRGB gamma -> linear light.
  const [r, g, b] = channels.map((c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));

  const x = 0.4124564 * r + 0.3575761 * g + 0.1804375 * b;
  const y = 0.2126729 * r + 0.7151522 * g + 0.072175 * b;
  const z = 0.0193339 * r + 0.119192 * g + 0.9503041 * b;

  const f = (t: number) => (t > LAB_DELTA ** 3 ? Math.cbrt(t) : t / (3 * LAB_DELTA * LAB_DELTA) + 4 / 29);
  const [fx, fy, fz] = [x, y, z].map((v, i) => f(v / D65_WHITE[i]));
  return [116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)];
}

const toRadians = (deg: number) => (deg * Math.PI) / 180;
const toDegrees = (rad: number) => (rad * 180) / Math.PI;

/** CIEDE2000 difference between two L*a*b* triples, with kL = kC = kH = 1. */
function ciede2000(lab1: [number, number, number], lab2: [number, number, number]): number {
  const [l1, a1, b1] = lab1;
  const [l2, a2, b2] = lab2;

  const c1 = Math.hypot(a1, b1);
  const c2 = Math.hypot(a2, b2);
  const cBar7 = ((c1 + c2) / 2) ** 7;
  const gFactor = 0.5 * (1 - Math.sqrt(cBar7 / (cBar7 + 25 ** 7)));

  const a1p = (1 + gFactor) * a1;
  const a2p = (1 + gFactor) * a2;
  const c1p = Math.hypot(a1p, b1);
  const c2p = Math.hypot(a2p, b2);

  const hue = (ap: number, bp: number) => {
    if (ap === 0 && bp === 0) return 0;
    const deg = toDegrees(Math.atan2(bp, ap));
    return deg < 0 ? deg + 360 : deg;
  };

  const h1p = hue(a1p, b1);
  const h2p = hue(a2p, b2);

  const dlp = l2 - l1;
  const dcp = c2p - c1p;

  const chromaProduct = c1p * c2p;
  let dhp = 0;
  if (chromaProduct !== 0) {
    dhp = h2p - h1p;
    if (dhp > 180) dhp -= 360;
    else if (dhp < -180) dhp += 360;
  }
  const dhpBig = 2 * Math.sqrt(chromaProduct) * Math.sin(toRadians(dhp) / 2);

  const lBar = (l1 + l2) / 2;
  const cBar = (c1p + c2p) / 2;

  let hBar: number;
  if (chromaProduct === 0) hBar = h1p + h2p;
  else if (Math.abs(h1p - h2p) <= 180) hBar = (h1p + h2p) / 2;
  else if (h1p + h2p < 360) hBar = (h1p + h2p + 360) / 2;
  else hBar = (h1p + h2p - 360) / 2;

  const t =
    1 -
    0.17 * Math.cos(toRadians(hBar - 30)) +
    0.24 * Math.cos(toRadians(2 * hBar)) +
    0.32 * Math.cos(toRadians(3 * hBar + 6)) -
    0.2 * Math.cos(toRadians(4 * hBar - 63));

  const cBarP7 = cBar ** 7;
  const rc = 2 * Math.sqrt(cBarP7 / (cBarP7 + 25 ** 7));
  const sl = 1 + (0.015 * (lBar - 50) ** 2) / Math.sqrt(20 + (lBar - 50) ** 2);
  const sc = 1 + 0.045 * cBar;
  const sh = 1 + 0.015 * cBar * t;
  const rt = -Math.sin(toRadians(2 * (30 * Math.exp(-(((hBar - 275) / 25) ** 2))))) * rc;

  const dlTerm = dlp / sl;
  const dcTerm = dcp / sc;
  const dhTerm = dhpBig / sh;
  return Math.sqrt(dlTerm ** 2 + dcTerm ** 2 + dhTerm ** 2 + rt * dcTerm * dhTerm);
}

/**
 * Perceptual distance between two hex colours, or null if either is unusable.
 *
 * A CIEDE2000 delta-E: ~1.0 is the threshold of a just-noticeable difference,
 * so these numbers are far smaller than the RGB distances they replaced and
 * cannot be compared against an RGB threshold.
 */
export function colorDistance(color1: string | undefined, color2: string | undefined): number | null {
  const lab1 = hexToLab(color1);
  const lab2 = hexToLab(color2);
  if (lab1 === null || lab2 === null) return null;
  return ciede2000(lab1, lab2);
}

/**
 * Whichever of two candidates looks closer to `required`.
 *
 * ⚠️ Among the spools the tolerance already admits, the FIRST in tray order used
 * to win — and tray order is where spools happen to sit in the AMS, not how
 * close they look. Eligibility is untouched (still `colorsAreSimilar`); this
 * only reorders candidates that already qualified.
 */
export function nearerColour<T extends { color?: string }>(
  incumbent: T | undefined,
  candidate: T,
  required: string | undefined,
): T {
  if (!incumbent) return candidate;
  const incumbentDistance = colorDistance(incumbent.color, required);
  const candidateDistance = colorDistance(candidate.color, required);
  if (candidateDistance === null) return incumbent;
  if (incumbentDistance === null) return candidate;
  return candidateDistance < incumbentDistance ? candidate : incumbent;
}

/**
 * Whether the unit's dryer heats `slot`, as the drying plan reads it (upstream
 * #3892): a rack AMS's dryer slots (an AMS 3H's drying zone, the P3C module's
 * slots on an AMS 3P), every slot of an AMS 2 Pro or AMS HT.
 */
export function isDryerSlot(
  unit: { module_type?: string | null; is_rack_ams?: boolean; dryer_slots?: number[] | null },
  slot: number,
): boolean {
  if (unit.is_rack_ams) return (unit.dryer_slots ?? []).includes(slot);
  return unit.module_type === 'n3f' || unit.module_type === 'n3s';
}

/**
 * The loaded external input feeding rack slot `slot`'s hotend on a direct rack:
 * slot k feeds PrintTool k + 1, and so does input 256 - (k + 1). Filament fed
 * through the hotend's bypass inlet (soft TPU) shows there while the slot
 * reports empty.
 */
export function rackExternalForSlot<T extends { id?: number | null; tray_type?: string | null }>(
  vtTrays: ReadonlyArray<T> | null | undefined,
  slot: number,
): T | undefined {
  return vtTrays?.find((vt) => !!vt.tray_type && vt.id != null && externalPrintTool(vt.id) === slot + 1);
}
