import type { SettingValue } from '../types/slicerSettings';
import { SLOT_VALUE_KEYS } from './processFilamentSlots';

/**
 * Bambu Studio's renumbering when `added` physical slots go in before a project's mixes (G01·Н §13,
 * `Plater.cpp` `remap_mixed_filament_ids`, `FilamentRemapper.cpp`): a slot up to `physical` keeps its
 * number, a later one (a mix) moves up by `added`. The backend builds the same map from the same two
 * numbers (`mixed_filaments.SlotMap`; shared vectors `__tests__/fixtures/slotMapVectors.json`).
 */
export function newSlot(old: number, physical: number, added: number): number {
  return old <= physical ? old : old + added;
}

/** The file's number of slicing slot `next`; `null` for an added slot. */
export function oldSlot(next: number, physical: number, added: number): number | null {
  if (next <= physical) return next;
  if (next <= physical + added) return null;
  return next - added;
}

const DIGITS = /^\s*\d+\s*$/;

/** A slot key's value with every slot it names moved by `move`; a value naming no slot (0, text) stays. */
function moved(value: SettingValue, move: (slot: number) => number | null): SettingValue | null {
  if (Array.isArray(value)) {
    const out = value.map((item) => moved(item as SettingValue, move));
    return out.some((item) => item === null) ? null : (out as SettingValue);
  }
  if (typeof value === 'number' && Number.isInteger(value) && value >= 1) return move(value);
  if (typeof value === 'string' && DIGITS.test(value) && Number(value) >= 1) {
    const slot = move(Number(value));
    return slot === null ? null : String(slot);
  }
  return value;
}

/**
 * `values` (the file's process, object or designer settings) with every slot they name in the slice's
 * numbering (backend `mixed_filaments.renumbered_slot_settings`). Nothing added: the same object.
 */
export function renumberSlotSettings<T extends Record<string, SettingValue>>(values: T, physical: number, added: number): T {
  if (!added) return values;
  const out: Record<string, SettingValue> = { ...values };
  for (const [key, value] of Object.entries(values)) {
    if (SLOT_VALUE_KEYS.has(key) && value !== undefined) out[key] = moved(value, (slot) => newSlot(slot, physical, added)) ?? value;
  }
  return out as T;
}

/**
 * Values typed in the dialog (in the slice's numbering) after the added count went from `before` to
 * `after`: a mix they name moves with it (only in a project with mixes); a value naming an added slot
 * that is gone goes, back to the preset's.
 */
export function typedAfterResize(
  values: Record<string, SettingValue>,
  physical: number,
  before: number,
  after: number,
  hasMixes: boolean,
): Record<string, SettingValue> {
  const out: Record<string, SettingValue> = {};
  for (const [key, value] of Object.entries(values)) {
    if (!SLOT_VALUE_KEYS.has(key)) {
      out[key] = value;
      continue;
    }
    const next = moved(value, (slot) => {
      const file = oldSlot(slot, physical, before);
      if (file === null) return slot > physical + after ? null : slot;
      return hasMixes ? newSlot(file, physical, after) : slot;
    });
    if (next !== null) out[key] = next;
  }
  return out;
}
