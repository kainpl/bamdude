import type { SlicerKind } from '../hooks/useSlicerHealth';
import type { DesignOverride, MixedFilament, ObjectSlotSettings } from '../types/plates';
import type { SettingValue } from '../types/slicerSettings';

/**
 * Process options whose integer value names a filament slot rather than a
 * quantity: 0 = "default / the object's own filament", 1..N = slot. The
 * support pair is on the Support page; the rest are the per-region pickers –
 * OrcaSlicer's `*_filament_id` and Bambu Studio's own `wall_filament`,
 * `sparse_infill_filament` and `solid_infill_filament` – and OrcaSlicer's
 * prime tower filament, which prints while the prime tower is on.
 */
const SUPPORT_SLOT_KEYS = ['support_filament', 'support_interface_filament'];
const PRIME_TOWER_SLOT_KEYS = ['wipe_tower_filament'];
const REGION_SLOT_KEYS = [
  'outer_wall_filament_id',
  'inner_wall_filament_id',
  'top_surface_filament_id',
  'bottom_surface_filament_id',
  'internal_solid_filament_id',
  'sparse_infill_filament_id',
  'wall_filament',
  'sparse_infill_filament',
  'solid_infill_filament',
];

export const FILAMENT_SLOT_OPTIONS: ReadonlySet<string> = new Set([
  ...SUPPORT_SLOT_KEYS,
  ...REGION_SLOT_KEYS,
  ...PRIME_TOWER_SLOT_KEYS,
]);

const STUDIO_MIX_KEYS = new Set([...SUPPORT_SLOT_KEYS, 'wall_filament', 'sparse_infill_filament', 'solid_infill_filament']);
const ORCA_NO_MIX_KEYS = new Set([...SUPPORT_SLOT_KEYS, ...PRIME_TOWER_SLOT_KEYS]);

/**
 * Whether the slicer's own GUI offers a mixed filament for this slot key (G01·Н §9). Bambu Studio
 * takes a mix in its six slot keys (`PrintConfig.cpp`, `FilamentRemapper.cpp` `FILAMENT_INT_KEYS`),
 * five of them in the panel; OrcaSlicer's GUI lists only the physical slots for the support pair and
 * the prime tower. While the slicer is not known, only where both offer one.
 */
export function offersMixes(slicer: SlicerKind | null, key: string): boolean {
  if (slicer === 'bambu_studio') return STUDIO_MIX_KEYS.has(key);
  if (slicer === 'orcaslicer') return !ORCA_NO_MIX_KEYS.has(key);
  return STUDIO_MIX_KEYS.has(key) && !ORCA_NO_MIX_KEYS.has(key);
}

/**
 * `slots` with the components of every mix among them, by the project's recipes (G01·Н §6, backend
 * `mixed_filaments.with_mix_components`): a mix prints from its components, so a slot set that names
 * one names them too. No recipes – the set as it is.
 */
export function withMixComponents(slots: ReadonlySet<number>, mixes: readonly MixedFilament[] | undefined): Set<number> {
  const out = new Set(slots);
  for (const mix of mixes ?? []) {
    if (slots.has(mix.slot)) for (const component of mix.components) out.add(component);
  }
  return out;
}

/**
 * Older names of these keys, each with the name both slicers read it as (their
 * `handle_legacy`; backend `threemf_tools.normalise_slot_keys`). OrcaSlicer's
 * own earlier region names follow: it reads a "1" in one of them as "0", and
 * Bambu Studio does not know them, so a "1" there names no slot.
 */
const LEGACY_SLOT_KEYS: Record<string, string> = {
  enable_wipe_tower: 'enable_prime_tower',
  support_material_enforce_layers: 'enforce_support_layers',
  support_material_extruder: 'support_filament',
  support_material_interface_extruder: 'support_interface_filament',
  wipe_tower_extruder: 'wipe_tower_filament',
  perimeter_extruder: 'wall_filament',
  infill_extruder: 'sparse_infill_filament',
  solid_infill_extruder: 'solid_infill_filament',
};
const ORCA_LEGACY_REGION_KEYS: Record<string, string> = {
  wall_filament_id: 'outer_wall_filament_id',
  outer_wall_filament: 'outer_wall_filament_id',
  inner_wall_filament: 'inner_wall_filament_id',
  top_solid_infill_filament: 'top_surface_filament_id',
  bottom_solid_infill_filament: 'bottom_surface_filament_id',
};

/**
 * Every key whose value names a filament slot, under its current or an older name (backend
 * `threemf_tools.SLOT_VALUE_KEYS`): what a renumbering of the slots moves (G01·Н §13).
 */
export const SLOT_VALUE_KEYS: ReadonlySet<string> = new Set([
  ...FILAMENT_SLOT_OPTIONS,
  ...Object.entries(LEGACY_SLOT_KEYS)
    .filter(([, current]) => FILAMENT_SLOT_OPTIONS.has(current))
    .map(([old]) => old),
  ...Object.keys(ORCA_LEGACY_REGION_KEYS),
]);

/** `values` with the older slot key names under their current ones; a current name wins. */
export function normaliseSlotKeys(values: Record<string, SettingValue>): Record<string, SettingValue> {
  const out: Record<string, SettingValue> = { ...values };
  for (const [old, current] of [...Object.entries(LEGACY_SLOT_KEYS), ...Object.entries(ORCA_LEGACY_REGION_KEYS)]) {
    if (!(old in out)) continue;
    let value = out[old];
    delete out[old];
    if (old in ORCA_LEGACY_REGION_KEYS && Number(single(value)) === 1) value = '0';
    if (!(current in out)) out[current] = value;
  }
  return out;
}

/**
 * The picked preset's values with what the slice carries from the file over
 * them whatever is ticked (#1881, backend `threemf_tools.support_carry`): the
 * file's support settings when it has supports on, less every key the file
 * offers among the designer's. The slice route carries an offered key only when
 * the request names it (`_declined_source_keys`, #2942) – a key the dialog sends
 * as a ticked file value the slicer takes and no refused combination holds back
 * (`settleSlice`), where it comes in with that value. A file that offers none of
 * the designer's settings declines none.
 */
export function withSupportCarry(
  presetValues: Record<string, SettingValue> | undefined,
  carry: Record<string, SettingValue> | undefined,
  offered: DesignOverride[],
): Record<string, SettingValue> | undefined {
  if (!presetValues || !carry) return presetValues;
  const offeredKeys = new Set(offered.map((o) => o.key));
  const out: Record<string, SettingValue> = { ...presetValues };
  for (const [key, value] of Object.entries(carry)) {
    if (offeredKeys.has(key)) continue;
    out[key] = value;
  }
  return out;
}

/**
 * What a slice will run with, in the precedence the settings panel shows: the
 * picked preset underneath, the designer's value for each key that is ticked,
 * and anything typed in the dialog on top.
 */
export function effectiveProcessValues(
  presetValues: Record<string, SettingValue> | undefined,
  sourceOverrides: DesignOverride[],
  sourceSelected: ReadonlySet<string> | undefined,
  values: Record<string, SettingValue>,
): Record<string, SettingValue> {
  const merged: Record<string, SettingValue> = { ...(presetValues ?? {}) };
  for (const o of sourceOverrides) {
    if (sourceSelected?.has(o.key)) merged[o.key] = o.value as SettingValue;
  }
  // An emptied field is not a value — leaving it in would read as "" and send
  // the rule reader to the schema default, past the preset.
  for (const [key, value] of Object.entries(values)) {
    if (value !== undefined && value !== '') merged[key] = value;
  }
  return merged;
}

function single(value: SettingValue | undefined) {
  return Array.isArray(value) && value.length === 1 ? value[0] : value;
}

const SUPPORTS_OFF = new Set<unknown>([false, 0, '0', 'false', 'False', '', undefined, null]);

/** A layer count (`raft_layers`, `enforce_support_layers`) above 0. */
const countsLayers = (value: SettingValue | undefined) => {
  const v = single(value);
  if (typeof v !== 'number' && typeof v !== 'string') return false;
  const n = Number(v);
  return Number.isInteger(n) && n > 0;
};

/**
 * The filament slots these process settings print with beyond the object
 * geometry (upstream #3736): the support slots while support material prints –
 * Bambu Studio's `has_support_material()`: supports on, support enforced for
 * the first layers, or a raft – every slot a region picker names, and
 * OrcaSlicer's prime tower slot while the prime tower is on. Older key names
 * count under their current ones. The backend reads the same keys the same way
 * (`threemf_tools.process_slots_in_config`).
 *
 * Wider than what OrcaSlicer prints, never narrower, on purpose (backend
 * `plate_process_slots`): it reads a Bambu Studio picker "1" as the object's
 * own filament and prints the tower's filament only on a plate whose objects,
 * supports and tool changes name more than one filament between them (one
 * named twice counts twice), but a slot left out takes another slot's profile, while a
 * slot kept only asks for one more.
 */
export function processFilamentSlots(settings: Record<string, SettingValue>): Set<number> {
  const values = normaliseSlotKeys(settings);
  const supportsOn =
    !SUPPORTS_OFF.has(single(values.enable_support)) ||
    countsLayers(values.enforce_support_layers) ||
    countsLayers(values.raft_layers);
  const keys = [
    ...REGION_SLOT_KEYS,
    ...(supportsOn ? SUPPORT_SLOT_KEYS : []),
    ...(SUPPORTS_OFF.has(single(values.enable_prime_tower)) ? [] : PRIME_TOWER_SLOT_KEYS),
  ];
  const slots = new Set<number>();
  for (const key of keys) {
    const slot = Number(single(values[key]));
    if (Number.isInteger(slot) && slot > 0) slots.add(slot);
  }
  return slots;
}

/**
 * The slots these settings print with on a plate whose objects lay their own
 * over them – an object's over the slice's, a part's over its object's – as
 * the slicer does (backend `threemf_tools.plate_process_slots`). The slice's
 * own count as well. An object that switches its own supports on prints the
 * support slot set here. A mix among them adds its components, by the
 * project's `mixes` (G01·Н §6): the slice lays its final slot set out the same.
 */
export function plateProcessFilamentSlots(
  values: Record<string, SettingValue>,
  objects: readonly ObjectSlotSettings[],
  mixes?: readonly MixedFilament[],
): Set<number> {
  const slots = processFilamentSlots(values);
  for (const { own, parts } of objects) {
    const effective = { ...normaliseSlotKeys(values), ...own };
    for (const slot of processFilamentSlots(effective)) slots.add(slot);
    for (const part of parts) {
      for (const slot of processFilamentSlots({ ...effective, ...part })) slots.add(slot);
    }
  }
  return withMixComponents(slots, mixes);
}
