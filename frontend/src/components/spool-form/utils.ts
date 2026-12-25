import { api } from '../../api/client';
import type { SlicerSetting, LocalPreset, BuiltinFilament } from '../../api/client';
import { installedNozzleDiameters } from '../../utils/amsHelpers';
import type { CalibrationProfile, ColorPreset, FilamentOption, NozzleTemps } from './types';
import type { CatalogColorOrder } from './catalogColors';
import { KNOWN_VARIANTS, DEFAULT_BRANDS, RECENT_COLORS_KEY, CATALOG_COLOR_ORDER_KEY, LAST_SPOOL_KEY, LAST_SPOOL_SPOOLMAN_KEY, MAX_RECENT_COLORS } from './constants';

/**
 * Fetch a printer's K-profiles across every nozzle it actually has installed
 * (#2618), flattened into the rows the PA-Profil picker renders.
 *
 * `getKProfiles` filters strictly by nozzle diameter and defaults to "0.4", so
 * the single call this replaces could only ever see 0.4 mm profiles — on a
 * dual-nozzle printer the 0.6 mm K value for the same filament was fetched by
 * nothing and the picker reported "1 match" where there were two. The irony was
 * that PAProfileSection already grouped profiles by nozzle; it simply never had
 * a second nozzle to group.
 *
 * Falls back to "0.4" when the printer has reported no nozzle hardware, which is
 * exactly the previous behaviour. Per-diameter failures are swallowed rather
 * than failing the batch — a printer that doesn't answer the endpoint yields no
 * rows, matching the try/catch each caller used to carry.
 */
export async function fetchPrinterCalibrations(
  printerId: number,
  status: { nozzles?: { nozzle_diameter?: string }[] } | null | undefined,
): Promise<CalibrationProfile[]> {
  const diameters = installedNozzleDiameters(status);
  const toFetch = diameters.length > 0 ? diameters : ['0.4'];
  const responses = await Promise.all(
    toFetch.map(d => api.getKProfiles(printerId, d).catch(() => null)),
  );
  const calibrations: CalibrationProfile[] = [];
  for (const res of responses) {
    if (!res) continue;
    for (const p of res.profiles) {
      calibrations.push({
        cali_idx: p.slot_id,
        filament_id: p.filament_id,
        setting_id: p.setting_id || '',
        name: p.name,
        k_value: parseFloat(p.k_value) || 0,
        n_coef: parseFloat(p.n_coef) || 0,
        extruder_id: p.extruder_id,
        nozzle_diameter: p.nozzle_diameter,
        nozzle_flow: nozzleFlowFromId(p.nozzle_id),
      });
    }
  }
  return calibrations;
}

// Bambu nozzle ids carry the flow class in their first two letters — the same
// table as the backend's `calibration_service._NOZZLE_PREFIX_TO_VOL_TYPE`.
const NOZZLE_PREFIX_TO_FLOW: Record<string, string> = {
  HS: 'standard',
  HH: 'high_flow',
  HU: 'tpu_high_flow',
  HB: 'e3d_high_flow',
  HY: 'hybrid',
  // A direct rack's (H3C / P3C) TPU285 hotend — Bambu Studio's letter T.
  HT: 'tpu285',
};

/**
 * The flow type a profile belongs to, read off its `nozzle_id` ("HH00-0.4").
 * A missing or unknown id is Standard — BambuStudio reads the absence that way,
 * and most firmware sends no nozzle id in the calibration table at all.
 */
export function nozzleFlowFromId(nozzleId: string | null | undefined): string {
  return NOZZLE_PREFIX_TO_FLOW[(nozzleId ?? '').slice(0, 2)] ?? 'standard';
}

function nozzleKey(diameter: string | number | null | undefined): string {
  const parsed = parseFloat(String(diameter ?? ''));
  return Number.isFinite(parsed) ? String(parsed) : '';
}

/**
 * The PA tab's name for one profile: printer, calibration index, extruder,
 * nozzle diameter and flow type.
 *
 * BambuStudio identifies a pressure-advance profile by filament + extruder +
 * nozzle diameter + nozzle flow type, and the printer numbers its table per
 * nozzle diameter — index 3 of the 0.4 mm table and index 3 of the 0.6 mm table
 * are different profiles. The key used to stop at the extruder, which made those
 * two one checkbox and let the save re-link whichever it met first.
 *
 * The one format every reader and writer of the selection goes through.
 */
export function profileSelectionKey(
  printerId: number | string,
  caliIdx: number,
  extruder: number | null | undefined,
  nozzleDiameter: string | number | null | undefined,
  nozzleFlow: string | null | undefined,
): string {
  return [printerId, caliIdx, extruder ?? 'null', nozzleKey(nozzleDiameter), nozzleFlow || 'standard'].join(':');
}

export function parseProfileSelectionKey(key: string): {
  printerId: number;
  caliIdx: number;
  extruder: string;
  nozzle: string;
  flow: string;
} {
  const [printerId, caliIdx, extruder, nozzle = '', flow = 'standard'] = key.split(':');
  return { printerId: parseInt(printerId), caliIdx: parseInt(caliIdx), extruder, nozzle, flow };
}

/**
 * The slot a selection occupies: a spool holds ONE profile per printer,
 * extruder, nozzle diameter and flow type — so a 0.4 mm and a 0.6 mm profile,
 * or a Standard and a High Flow one, sit side by side, while a second profile
 * for the same nozzle replaces the first.
 */
export function profileSelectionGroup(key: string): string {
  const { printerId, extruder, nozzle, flow } = parseProfileSelectionKey(key);
  return [printerId, extruder, nozzle, flow].join(':');
}

/** The selection key of a profile the picker is showing. */
export function calibrationSelectionKey(printerId: number | string, cal: CalibrationProfile): string {
  return profileSelectionKey(printerId, cal.cali_idx, cal.extruder_id, cal.nozzle_diameter, cal.nozzle_flow);
}

// Offline fallback uses the family IDs and names from the Bambu catalog.
const FALLBACK_PRESETS: FilamentOption[] = [
  ['GFA00', 'Bambu PLA Basic'],
  ['GFA01', 'Bambu PLA Matte'],
  ['GFL99', 'Generic PLA'],
  ['GFG00', 'Bambu PETG Basic'],
  ['GFG99', 'Generic PETG'],
  ['GFB00', 'Bambu ABS'],
  ['GFB99', 'Generic ABS'],
  ['GFB01', 'Bambu ASA'],
  ['GFU01', 'Bambu TPU 95A'],
  ['GFU99', 'Generic TPU'],
  ['GFC00', 'Bambu PC'],
  ['GFN99', 'Generic PA'],
  ['GFA50', 'Bambu PLA-CF'],
  ['GFG50', 'Bambu PETG-CF'],
  ['GFN03', 'Bambu PA-CF'],
  ['GFS04', 'Bambu PVA'],
  ['GFS00', 'Bambu Support W'],
  ['GFS01', 'Bambu Support G'],
].map(([code, name]) => ({ code, name, displayName: name, isCustom: false, allCodes: [code] }));

// Parse a slicer preset name to extract brand, material, and variant
export function parsePresetName(name: string): { brand: string; material: string; variant: string } {
  // Remove @printer suffix (e.g., "@Bambu Lab H2D 0.4 nozzle")
  let cleanName = name.replace(/@.*$/, '').trim();
  // Remove (Custom) tag
  cleanName = cleanName.replace(/\(Custom\)/i, '').trim();
  // Remove leading # or * markers
  cleanName = cleanName.replace(/^[#*]+\s*/, '').trim();

  // Materials list - order matters (longer/more specific first)
  const materials = [
    'PLA-CF', 'PETG-CF', 'ABS-GF', 'ASA-CF', 'PA-CF', 'PAHT-CF', 'PA6-CF', 'PA6-GF',
    'PPA-CF', 'PPA-GF', 'PET-CF', 'PPS-CF', 'PC-CF', 'PC-ABS', 'ABS-GF',
    'PCTG', 'PETG', 'PLA', 'ABS', 'ASA', 'PC', 'PA', 'TPU', 'PVA', 'HIPS', 'BVOH', 'PPS', 'PEEK', 'PEI',
  ];

  // Find material in the name
  let material = '';
  let materialIdx = -1;
  for (const m of materials) {
    const idx = cleanName.toUpperCase().indexOf(m.toUpperCase());
    if (idx !== -1) {
      material = m;
      materialIdx = idx;
      break;
    }
  }

  // Brand is everything before the material
  let brand = '';
  if (materialIdx > 0) {
    brand = cleanName.substring(0, materialIdx).trim();
    brand = brand.replace(/[-_\s]+$/, '');
  }

  // Everything after material is potential variant
  let afterMaterial = '';
  if (materialIdx !== -1 && material) {
    afterMaterial = cleanName.substring(materialIdx + material.length).trim();
    afterMaterial = afterMaterial.replace(/^[-_\s]+/, '');
  }

  // Check for known variant - could be before OR after material
  let variant = '';

  // First check after material (most common)
  for (const v of KNOWN_VARIANTS) {
    if (afterMaterial.toLowerCase().includes(v.toLowerCase())) {
      variant = v;
      break;
    }
  }

  // If no variant found after material, check if brand contains a known variant
  if (!variant && brand) {
    for (const v of KNOWN_VARIANTS) {
      const variantPattern = new RegExp(`\\s+${v}$`, 'i');
      if (variantPattern.test(brand)) {
        variant = v;
        brand = brand.replace(variantPattern, '').trim();
        break;
      }
    }
  }

  return { brand, material, variant };
}

/** The brand a filament preset stands for. A stock preset's name starts with it;
 *  a person names their own after the printer as well ("A1 Mini Sunlu PETG"), so
 *  theirs is the vendor the preset carries, or none. */
export function presetBrand(preset: SlicerSetting | LocalPreset): string {
  if ('setting_id' in preset && !preset.is_custom) return parsePresetName(preset.name).brand;
  return preset.filament_vendor?.trim() ?? '';
}

/** The known brands and those of the presets, in that order. */
export function extractBrandsFromPresets(presets: SlicerSetting[], localPresets: LocalPreset[] = []): string[] {
  return [...DEFAULT_BRANDS, ...[...presets, ...localPresets].map(presetBrand).filter((brand) => brand.length > 1)];
}

/** Every brand once, whatever its case, as the first list to name it spells it. */
export function mergeBrands(...sources: string[][]): string[] {
  const byKey = new Map<string, string>();
  for (const brand of sources.flat()) {
    const key = brand.toLowerCase();
    if (brand && !byKey.has(key)) byKey.set(key, brand);
  }
  return Array.from(byKey.values()).sort((a, b) => a.localeCompare(b));
}

/** A brand the way the brand list spells it, so one brand is not kept as two. */
export function listedBrand(brand: string, brands: string[]): string {
  const key = brand.trim().toLowerCase();
  return brands.find((known) => known.toLowerCase() === key) ?? brand;
}

// Build filament options from local presets (OrcaSlicer / BambuStudio imports).
// Each preset gets its own entry — no base-name collapse — so the spool form
// shows all per-printer/per-nozzle variants the user has imported. The spool
// itself is printer-agnostic, so the variant the user picks just becomes the
// stored slicer_filament code (consumed by normalize_slicer_filament during
// slicing — kept as preset.filament_type when available so the existing
// "GFL05"-style normalisation still resolves).
function buildLocalFilamentOptions(localPresets: LocalPreset[]): FilamentOption[] {
  const filamentPresets = localPresets.filter(p => p.preset_type === 'filament');
  if (filamentPresets.length === 0) return [];

  const options: FilamentOption[] = filamentPresets.map(preset => {
    // Use the unique preset.id (stringified) as the code so each local
    // preset has its own identity. Earlier this was preset.filament_type
    // (e.g. "PLA") which collapsed every PLA local preset onto the same
    // code — picking any of them saved slicer_filament="PLA", a material
    // name the backend cannot resolve back to a specific preset row
    // (upstream Bambuddy #1387 / commit dd3e3f80). The backend handler
    // at inventory.py expects numeric IDs for local-preset slicer_filament
    // values. ``allCodes`` still carries the legacy filament_type so
    // ``findPresetOption`` resolves existing saved spools that have the
    // old material-name code.
    const code = String(preset.id);
    const legacyCode = preset.filament_type || code;
    const allCodes = Array.from(new Set([code, legacyCode]));
    return {
      code,
      name: preset.name,
      displayName: preset.name,
      isCustom: false,
      allCodes,
    };
  });
  return options.sort((a, b) => a.displayName.localeCompare(b.displayName));
}

// Build filament options by merging cloud presets, local profiles, and built-in
// filaments — matching the behaviour of ConfigureAmsSlotModal. Earlier versions
// were precedence-based (cloud-only when cloud had any presets), which silently
// hid Local Profiles from users logged into Bambu Cloud — see upstream #1248.
//
// Cloud / local presets are *not* collapsed by base name: the spool form is
// printer-agnostic, so all P1S / X1C / A1 variants of "Bambu PLA Basic"
// render as separate rows. The user picks the one they want and its setting_id
// is what gets persisted. AMS Slot is per-printer (it filters); the spool form
// is union-of-all (it doesn't).
export function buildFilamentOptions(
  cloudPresets: SlicerSetting[],
  configuredPrinterModels: Set<string>,
  localPresets?: LocalPreset[],
  builtinFilaments?: BuiltinFilament[],
): FilamentOption[] {
  const customPresets: FilamentOption[] = [];
  const defaultPresets: FilamentOption[] = [];
  const cloudCodes = new Set<string>();

  // 1. Cloud presets — each setting_id gets its own entry.
  for (const preset of cloudPresets) {
    if (preset.is_custom) {
      // Custom presets: include if matches configured printers or no printer filter
      const presetNameUpper = preset.name.toUpperCase();
      const matchesPrinter = configuredPrinterModels.size === 0 ||
        Array.from(configuredPrinterModels).some(model => presetNameUpper.includes(model)) ||
        !presetNameUpper.includes('@');

      if (matchesPrinter) {
        customPresets.push({
          code: preset.setting_id,
          name: preset.name,
          displayName: `${preset.name} (Custom)`,
          isCustom: true,
          allCodes: [preset.setting_id],
        });
        cloudCodes.add(preset.setting_id);
      }
    } else {
      defaultPresets.push({
        code: preset.setting_id,
        name: preset.name,
        displayName: preset.name,
        isCustom: false,
        allCodes: [preset.setting_id],
      });
      cloudCodes.add(preset.setting_id);
    }
  }

  // 2. Local profiles (OrcaSlicer / BambuStudio imports)
  const localOptions = localPresets && localPresets.length > 0
    ? buildLocalFilamentOptions(localPresets)
    : [];

  // 3. Built-in filaments — only those not already represented by a cloud preset.
  // Cloud setting_ids look like "GFSA00", built-in filament_ids look like "GFA00";
  // map between the two so we don't render the same filament twice.
  const builtinOptions: FilamentOption[] = [];
  if (builtinFilaments && builtinFilaments.length > 0) {
    for (const bf of builtinFilaments) {
      if (bf.retired) continue;
      const settingId = bf.filament_id.startsWith('GF')
        ? 'GFS' + bf.filament_id.slice(2)
        : bf.filament_id;
      if (cloudCodes.has(bf.filament_id) || cloudCodes.has(settingId)) continue;
      builtinOptions.push({
        code: bf.filament_id,
        name: bf.name,
        displayName: bf.name,
        isCustom: false,
        allCodes: [bf.filament_id, settingId],
      });
    }
  }

  const merged = [
    ...customPresets,
    ...defaultPresets,
    ...localOptions,
    ...builtinOptions,
  ];

  // 4. Hardcoded fallback only when literally every source is empty.
  if (merged.length === 0) return FALLBACK_PRESETS;

  return merged.sort((a, b) => a.displayName.localeCompare(b.displayName));
}

// Find selected preset option
export function findPresetOption(
  slicerFilament: string,
  filamentOptions: FilamentOption[],
): FilamentOption | undefined {
  if (!slicerFilament) return undefined;

  // First try exact match on primary code
  let option = filamentOptions.find(o => o.code === slicerFilament);
  if (!option) {
    // Try matching against any code in allCodes
    option = filamentOptions.find(o => o.allCodes.includes(slicerFilament));
  }
  if (!option) {
    // Try case-insensitive match
    const slicerLower = slicerFilament.toLowerCase();
    option = filamentOptions.find(o =>
      o.code.toLowerCase() === slicerLower ||
      o.allCodes.some(c => c.toLowerCase() === slicerLower),
    );
  }
  return option;
}

// Recent colors management
export function loadRecentColors(): ColorPreset[] {
  try {
    const stored = localStorage.getItem(RECENT_COLORS_KEY);
    if (stored) {
      return JSON.parse(stored) as ColorPreset[];
    }
  } catch {
    // Ignore errors
  }
  return [];
}

// The last created spool (upstream #3619). Only what describes the product
// and where it lives is carried: the filament family and its name, brand,
// material, subtype, label and empty-spool weight, location, price and
// category. Colour, note, usage, tag data, drying date, lot, material number
// and threshold are the spool's own.
export interface LastSpool {
  brand?: string;
  material?: string;
  subtype?: string;
  filament_family_id?: string;
  slicer_filament?: string;
  slicer_filament_name?: string;
  label_weight?: number;
  core_weight?: number;
  core_weight_catalog_id?: number | null;
  location_id?: number | null;
  cost_per_kg?: number | null;
  category?: string;
}

export type LastSpoolMode = 'builtin' | 'spoolman';

const lastSpoolKey = (mode: LastSpoolMode) => (mode === 'spoolman' ? LAST_SPOOL_SPOOLMAN_KEY : LAST_SPOOL_KEY);

const isRecordId = (v: unknown): v is number => typeof v === 'number' && Number.isInteger(v) && v > 0;

/** Reads the remembered spool; every field is type-checked, anything else is ignored. */
export function loadLastSpool(mode: LastSpoolMode): LastSpool | null {
  try {
    const raw = localStorage.getItem(lastSpoolKey(mode));
    if (!raw) return null;
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return null;
    const o = parsed as Record<string, unknown>;
    if (o.v !== 1) return null;
    const out: LastSpool = {};
    for (const key of ['brand', 'material', 'subtype', 'filament_family_id', 'slicer_filament', 'slicer_filament_name', 'category'] as const) {
      const value = o[key];
      if (typeof value === 'string' && value.trim()) out[key] = value;
    }
    if (typeof o.label_weight === 'number' && Number.isFinite(o.label_weight) && o.label_weight > 0) {
      out.label_weight = o.label_weight;
    }
    if (typeof o.core_weight === 'number' && Number.isFinite(o.core_weight) && o.core_weight >= 0) {
      out.core_weight = o.core_weight;
    }
    if (typeof o.cost_per_kg === 'number' && Number.isFinite(o.cost_per_kg) && o.cost_per_kg >= 0) {
      out.cost_per_kg = o.cost_per_kg;
    }
    if (isRecordId(o.core_weight_catalog_id)) out.core_weight_catalog_id = o.core_weight_catalog_id;
    if (isRecordId(o.location_id)) out.location_id = o.location_id;
    return Object.keys(out).length > 0 ? out : null;
  } catch {
    return null;
  }
}

/** Remembers a just-created spool for the next Add Spool. Never throws. */
export function saveLastSpool(mode: LastSpoolMode, data: LastSpool): void {
  try {
    localStorage.setItem(lastSpoolKey(mode), JSON.stringify({
      v: 1,
      brand: data.brand ?? '',
      material: data.material ?? '',
      subtype: data.subtype ?? '',
      filament_family_id: data.filament_family_id ?? '',
      slicer_filament: data.slicer_filament ?? '',
      slicer_filament_name: data.slicer_filament_name ?? '',
      label_weight: data.label_weight ?? null,
      core_weight: data.core_weight ?? null,
      core_weight_catalog_id: data.core_weight_catalog_id ?? null,
      location_id: data.location_id ?? null,
      cost_per_kg: data.cost_per_kg ?? null,
      category: data.category ?? '',
    }));
  } catch {
    // Storage unavailable: the next form just starts empty.
  }
}

// Catalog colour order (upstream #3633): anything but 'color' means 'name'.
export function loadCatalogColorOrder(): CatalogColorOrder {
  try {
    return localStorage.getItem(CATALOG_COLOR_ORDER_KEY) === 'color' ? 'color' : 'name';
  } catch {
    return 'name';
  }
}

export function saveCatalogColorOrder(order: CatalogColorOrder): void {
  try {
    localStorage.setItem(CATALOG_COLOR_ORDER_KEY, order);
  } catch {
    // Storage unavailable: the order is kept for this form only.
  }
}

// Split a dropdown's options into the ones the catalog pairs with the other
// field's current value and everything else (upstream #1905, #3619). Suggestions
// are only a sort order — nothing is ever hidden. `key` lets non-string options
// be matched by a text key.
export function splitSuggested<T = string>(
  options: T[],
  suggested: string[],
  key: (option: T) => string = (o) => String(o),
): { top: T[]; rest: T[] } {
  if (suggested.length === 0) return { top: [], rest: options };
  const keys = new Set(suggested.map(s => s.toLowerCase()));
  return {
    top: options.filter(o => keys.has(key(o).toLowerCase())),
    rest: options.filter(o => !keys.has(key(o).toLowerCase())),
  };
}

// Catalog entries whose name starts with the brand, or one of its aliases (see
// catalogColors.brandAliases), as a whole word: brand "Polymaker" →
// "PolyMaker - Cardboard" and "PolyTerra PLA - Cardboard", brand "PolyTerra" →
// both as well (upstream #3619). Returns the matching names (case-insensitive).
export function brandSuggestedNames(names: string[], brand: string, aliases: string[] = []): string[] {
  const prefixes = [brand, ...aliases].map(p => p.trim().toLowerCase()).filter(Boolean);
  if (!brand.trim()) return [];
  return names.filter(n => {
    const l = n.trim().toLowerCase();
    return prefixes.some(b => l.startsWith(b) && (l.length === b.length || !/[a-z0-9]/.test(l[b.length])));
  });
}

// Nozzle temperature range (upstream #3769) ------------------------------------

// What a nozzle can be set to, with room above the hottest filaments (PEEK, PEI).
const NOZZLE_TEMP_MAX_C = 500;

export interface ReadNozzleTemps {
  min: number | null;
  max: number | null;
  // An i18n key under `inventory.`, or null when the range can be saved.
  error: 'nozzleTempIncomplete' | 'nozzleTempInvalid' | null;
}

/**
 * The range as numbers, or why it cannot be saved. Both empty is no range; one
 * alone is not a range, and neither is a pair that does not ascend.
 */
export function readNozzleTemps(temps: NozzleTemps): ReadNozzleTemps {
  const rawMin = temps.min.trim();
  const rawMax = temps.max.trim();
  if (!rawMin && !rawMax) return { min: null, max: null, error: null };
  if (!rawMin || !rawMax) return { min: null, max: null, error: 'nozzleTempIncomplete' };
  const min = Number(rawMin);
  const max = Number(rawMax);
  const whole = (n: number) => Number.isInteger(n) && n > 0 && n <= NOZZLE_TEMP_MAX_C;
  if (!whole(min) || !whole(max) || min > max) return { min: null, max: null, error: 'nozzleTempInvalid' };
  return { min, max, error: null };
}

/**
 * The nozzle range a save carries. A range the user typed, or a picked filament
 * filled in, is sent (empty included: it clears the stored one). Without that an
 * edit sends nothing, so it keeps what a tag, the API or an import set (upstream
 * #3768); a copy takes the source spool's. Spoolman keeps the range on the
 * filament and Quick Add has no field for it: neither sends one.
 */
export function nozzleTempsPayload(
  temps: NozzleTemps,
  { isCopying, omit }: { isCopying: boolean; omit: boolean },
): { nozzle_temp_min?: number | null; nozzle_temp_max?: number | null } {
  if (omit) return {};
  if (temps.source === 'own') {
    // Handed on exactly as stored, whatever it holds: the user did not enter it.
    if (!isCopying) return {};
    const stored = (raw: string) => (raw.trim() ? Number(raw) : null);
    return { nozzle_temp_min: stored(temps.min), nozzle_temp_max: stored(temps.max) };
  }
  if (temps.source === 'none') return {};
  const { min, max } = readNozzleTemps(temps);
  return { nozzle_temp_min: min, nozzle_temp_max: max };
}

export function saveRecentColor(color: ColorPreset, currentRecent: ColorPreset[]): ColorPreset[] {
  const filtered = currentRecent.filter(
    c => c.hex.toUpperCase() !== color.hex.toUpperCase(),
  );
  const updated = [color, ...filtered].slice(0, MAX_RECENT_COLORS);

  try {
    localStorage.setItem(RECENT_COLORS_KEY, JSON.stringify(updated));
  } catch {
    // Ignore errors
  }

  return updated;
}

// Normalize a slicer-preset code (whatever shape the spool form stored)
// to the Bambu filament_id (GF*-form, no "S"). Returns null when the code
// can't be resolved synchronously — caller falls back to name-based match.
//
// Cases:
//   - "GFG99" / built-in filament_id → already correct, returned as-is.
//   - "GFSG99" / cloud setting_id    → strip the "S" → "GFG99".
//   - "GFS00" / a SUPPORT family     → returned as-is: the S is the family's
//                                      own (Support W, Support G, PVA …), and
//                                      its preset is "GFSS00".
//   - "P<uuid>" / cloud user preset  → null (filament_id only available via
//                                      ``api.getCloudSettingDetail``; the
//                                      caller passes the resolved value via
//                                      ``targetFilamentId`` instead).
//   - numeric local-preset id        → null.
//   - material name ("PETG")          → null (fallback to name-based match).
//
// ⚠️ "GFS" is not a reliable marker of a setting_id — decide by SHAPE. Every
// Bambu family id is `GF` + one letter + two digits or `GF` + three letters +
// two digits; no setting_id is. Deciding by prefix turned "GFS00" into "GF00",
// an id that exists nowhere, and the form sent it as the spool's family — the
// server refused with `unknown filament family`, so nothing on a support
// spool in an AMS could be saved, not even its weight (2026-09-04). The
// backend's `utils/filament_ids.py` applies the same rule; keep them equal.
const FAMILY_ID_SHAPE = /^GF[A-Z](?:[A-Z]{2})?\d{2}$/;

export function normalizeSlicerCodeToFilamentId(code: string | null | undefined): string | null {
  if (!code) return null;
  const base = code.includes('_') ? code.split('_')[0] : code;
  if (FAMILY_ID_SHAPE.test(base)) return base;
  if (base.startsWith('GFS')) {
    const stripped = 'GF' + base.slice(3);
    if (FAMILY_ID_SHAPE.test(stripped)) return stripped;
  }
  if (base.startsWith('GF')) return base;
  return null;
}

// Resolve the filament_id to match K-profiles / colours against, preferring a
// custom preset's INHERITED BASE over its own id. ``slicerCode`` is the
// spool's preset id; ``cloudDetail`` is the (optional) result of
// ``getCloudSettingDetail`` for a P-prefix preset, which carries ``base_id``
// (e.g. "GFSG99" for Generic PETG) plus the custom ``filament_id``.
//
// Custom filaments (e.g. "Sunlu PETG крило") are calibrated on the printer
// under their base ("Generic PETG" → GFG99), so matching must resolve to the
// base — otherwise the K-profile/colour lists come up empty (the custom
// ``filament_id`` never appears in the printer's K-profile table).
export function resolveTargetFilamentId(
  slicerCode: string | null | undefined,
  cloudDetail: { base_id?: string | null; filament_id?: string | null } | null | undefined,
): string | null {
  const sync = normalizeSlicerCodeToFilamentId(slicerCode);
  if (sync) return sync;
  if (cloudDetail?.base_id) return normalizeSlicerCodeToFilamentId(cloudDetail.base_id);
  return cloudDetail?.filament_id ?? null;
}

// Check if a calibration matches the spool's filament selection.
//
// Preferred path (when we can resolve a filament_id from the spool):
//   ``cal.filament_id === target`` — exact ID equality across the two Bambu
//   formats (printer uses GF*, cloud presets use GFS*). This is robust to
//   profile name spellings ("Bambu PETG Basic", "PETG K=0.025", localized
//   text) which used to silently miss matches.
//
// Fallback (no slicer_filament or its filament_id can't be resolved sync):
//   the legacy parsePresetName(cal.name) string match on brand/material/
//   variant. Keep this so manually-filled spools (brand/material only, no
//   slicer preset) still surface relevant profiles.
export function isMatchingCalibration(
  cal: { name?: string; filament_id?: string },
  formData: { material: string; brand: string; subtype: string; slicer_filament?: string },
  // Caller may pass a pre-resolved filament_id (e.g., from an async cloud
  // detail fetch for a P-prefix preset). When provided it overrides the
  // sync derivation below.
  targetFilamentId?: string | null,
): boolean {
  const resolvedTarget = targetFilamentId ?? normalizeSlicerCodeToFilamentId(formData.slicer_filament);
  if (resolvedTarget && cal.filament_id) {
    return cal.filament_id === resolvedTarget;
  }

  // No filament_id available on either side → fall back to name-based match.
  if (!formData.material) return false;

  const profileName = cal.name || '';

  // Remove flow type prefixes
  const cleanName = profileName
    .replace(/^High Flow[_\s]+/i, '')
    .replace(/^Standard[_\s]+/i, '')
    .replace(/^HF[_\s]+/i, '')
    .replace(/^S[_\s]+/i, '')
    .trim();

  const parsed = parsePresetName(cleanName);

  // Match material (required)
  const materialMatch = parsed.material.toUpperCase() === formData.material.toUpperCase();
  if (!materialMatch) return false;

  // Match brand if specified in form
  if (formData.brand) {
    const brandMatch = parsed.brand.toLowerCase().includes(formData.brand.toLowerCase()) ||
      formData.brand.toLowerCase().includes(parsed.brand.toLowerCase());
    if (!brandMatch) return false;
  }

  // Match variant/subtype if specified in form
  if (formData.subtype) {
    const variantMatch = parsed.variant.toLowerCase().includes(formData.subtype.toLowerCase()) ||
      formData.subtype.toLowerCase().includes(parsed.variant.toLowerCase()) ||
      cleanName.toLowerCase().includes(formData.subtype.toLowerCase());
    if (!variantMatch) return false;
  }

  return true;
}
