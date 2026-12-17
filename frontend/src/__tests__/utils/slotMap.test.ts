/**
 * The slot map of a project with mixes when filaments are added (G01·Н §13): Bambu Studio's
 * renumbering (`Plater.cpp` `remap_mixed_filament_ids`) – a slot up to the physical count keeps its
 * number, a mix moves up by the added count. The backend builds the same map from the same two numbers
 * (`mixed_filaments.SlotMap`); both read the shared vectors.
 */
import { describe, expect, it } from 'vitest';

import vectors from '../fixtures/slotMapVectors.json';
import { newSlot, oldSlot, renumberSlotSettings, typedAfterResize } from '../../utils/slotMap';

describe('slotMap', () => {
  it.each(vectors)('physical $physical, added $added: $old ↔ $new', ({ physical, added, old, new: next }) => {
    expect(newSlot(old, physical, added)).toBe(next);
    expect(oldSlot(next, physical, added)).toBe(old);
  });

  it('an added slot is no slot of the file', () => {
    expect(oldSlot(3, 2, 2)).toBeNull();
    expect(oldSlot(4, 2, 2)).toBeNull();
    expect(oldSlot(5, 2, 2)).toBe(3);
  });

  it('renumbers the slot keys a file names, current and older names alike, and nothing else', () => {
    const file = {
      support_filament: '3',
      support_interface_filament: 0,
      wall_filament: 4,
      sparse_infill_filament: ['3'],
      support_material_extruder: '4',
      wall_loops: '3',
      enable_support: '1',
    };
    expect(renumberSlotSettings(file, 2, 1)).toEqual({
      support_filament: '4',
      support_interface_filament: 0,
      wall_filament: 5,
      sparse_infill_filament: ['4'],
      support_material_extruder: '5',
      wall_loops: '3',
      enable_support: '1',
    });
    // Nothing added: the same object.
    expect(renumberSlotSettings(file, 2, 0)).toBe(file);
  });

  it('a typed mix moves with an added or removed slot; a value naming the removed slot goes', () => {
    // Physical 2, mix 3 (file). Typed while one slot was added: the mix is 4, the added slot 3.
    const typed = { support_filament: '4', wall_filament: '3', sparse_infill_filament: '1', wall_loops: '4' };
    expect(typedAfterResize(typed, 2, 1, 2, true)).toEqual({
      support_filament: '5',
      wall_filament: '3',
      sparse_infill_filament: '1',
      wall_loops: '4',
    });
    expect(typedAfterResize(typed, 2, 1, 0, true)).toEqual({
      support_filament: '3',
      sparse_infill_filament: '1',
      wall_loops: '4',
    });
    // No mixes: nothing moves; the removed slot's value still goes.
    expect(typedAfterResize({ support_filament: '3', wall_filament: '2' }, 2, 1, 0, false)).toEqual({
      wall_filament: '2',
    });
  });
});
