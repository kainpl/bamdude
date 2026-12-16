import type { DesignOverride, ObjectSlotSettings } from '../types/plates';
import type { SettingValue } from '../types/slicerSettings';

/**
 * Process options whose integer value names a filament slot rather than a
 * quantity: 0 = "default / the object's own filament", 1..N = slot. The
 * support pair is on the Support page; the rest are the per-region pickers –
 * OrcaSlicer's `*_filament_id` and Bambu Studio's own `wall_filament`,
 * `sparse_infill_filament` and `solid_infill_filament`.
 */
const SUPPORT_SLOT_KEYS = ['support_filament', 'support_interface_filament'];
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

export const FILAMENT_SLOT_OPTIONS: ReadonlySet<string> = new Set([...SUPPORT_SLOT_KEYS, ...REGION_SLOT_KEYS]);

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

const single = (value: SettingValue | undefined) =>
  Array.isArray(value) && value.length === 1 ? value[0] : value;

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
 * the first layers, or a raft – and every slot a region picker names. The
 * backend reads the same keys the same way
 * (`threemf_tools.process_slots_in_config`).
 */
export function processFilamentSlots(values: Record<string, SettingValue>): Set<number> {
  const supportsOn =
    !SUPPORTS_OFF.has(single(values.enable_support)) ||
    countsLayers(values.enforce_support_layers) ||
    countsLayers(values.raft_layers);
  const keys = supportsOn ? [...REGION_SLOT_KEYS, ...SUPPORT_SLOT_KEYS] : REGION_SLOT_KEYS;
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
 * support slot set here.
 */
export function plateProcessFilamentSlots(
  values: Record<string, SettingValue>,
  objects: readonly ObjectSlotSettings[],
): Set<number> {
  const slots = processFilamentSlots(values);
  for (const { own, parts } of objects) {
    const effective = { ...values, ...own };
    for (const slot of processFilamentSlots(effective)) slots.add(slot);
    for (const part of parts) {
      for (const slot of processFilamentSlots({ ...effective, ...part })) slots.add(slot);
    }
  }
  return slots;
}
