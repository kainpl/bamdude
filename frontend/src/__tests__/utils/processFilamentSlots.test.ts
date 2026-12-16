import { describe, expect, it } from 'vitest';
import {
  effectiveProcessValues,
  normaliseSlotKeys,
  plateProcessFilamentSlots,
  processFilamentSlots,
  withSupportCarry,
} from '../../utils/processFilamentSlots';

// Upstream #3736: the slots a slice's process settings print with beyond the geometry.
describe('processFilamentSlots', () => {
  it('counts the support slots only while supports are on', () => {
    expect(processFilamentSlots({ enable_support: '1', support_filament: '2', support_interface_filament: '3' })).toEqual(
      new Set([2, 3]),
    );
    expect(processFilamentSlots({ enable_support: '0', support_filament: '2' })).toEqual(new Set());
    expect(processFilamentSlots({ support_filament: '2' })).toEqual(new Set());
    expect(processFilamentSlots({ enable_support: true, support_filament: 2 })).toEqual(new Set([2]));
  });

  it('counts a region picker whatever the supports', () => {
    expect(processFilamentSlots({ enable_support: '0', sparse_infill_filament_id: '4', outer_wall_filament_id: 2 })).toEqual(
      new Set([2, 4]),
    );
  });

  it.each(['wall_filament', 'sparse_infill_filament', 'solid_infill_filament'])(
    "counts Bambu Studio's own region picker %s",
    (key) => {
      expect(processFilamentSlots({ enable_support: '0', [key]: '2' })).toEqual(new Set([2]));
    },
  );

  it.each([[{ raft_layers: '3' }], [{ raft_layers: [2] }], [{ enforce_support_layers: '5' }]])(
    'counts the support slots while a raft or enforced layers print them, supports off (%j)',
    (support) => {
      const values = { enable_support: '0', support_filament: '2', support_interface_filament: '3', ...support };
      expect(processFilamentSlots(values)).toEqual(new Set([2, 3]));
    },
  );

  it('no raft and no enforced layers keep the support slots out', () => {
    expect(
      processFilamentSlots({ enable_support: '0', raft_layers: '0', enforce_support_layers: 'x', support_filament: '2' }),
    ).toEqual(new Set());
  });

  it('reads a null as supports off, as the backend does', () => {
    expect(processFilamentSlots({ enable_support: null, support_filament: '2' } as never)).toEqual(new Set());
  });

  it('reads one-element lists, and 0 or junk is no slot', () => {
    expect(processFilamentSlots({ enable_support: ['1'], support_interface_filament: ['3'] })).toEqual(new Set([3]));
    // A list that turns supports off is off: the array itself is no value of the off set.
    expect(processFilamentSlots({ enable_support: ['0'], support_filament: ['2'] })).toEqual(new Set());
    expect(processFilamentSlots({ enable_support: '1', support_filament: '0', support_interface_filament: 'x' })).toEqual(
      new Set(),
    );
  });
});

describe('effectiveProcessValues', () => {
  it('layers the preset, the ticked design keys and the dialog', () => {
    const merged = effectiveProcessValues(
      { enable_support: '0', support_filament: '0' },
      [
        { key: 'enable_support', value: '1', printer_coupled: false, preset_defining: false },
        { key: 'wall_loops', value: '5', printer_coupled: false, preset_defining: false },
      ],
      new Set(['enable_support']),
      { support_filament: '2', wall_loops: '' },
    );

    expect(merged).toEqual({ enable_support: '1', support_filament: '2' });
  });
});

// What an object or a part sets for itself in the file, laid over the slice's settings as the slicer lays it.
describe('plateProcessFilamentSlots', () => {
  const object = (own: Record<string, string>, parts: Record<string, string>[] = []) => ({ own, parts });

  it("an object that switches its own supports on prints the slice's support slot", () => {
    const values = { enable_support: '0', support_filament: '2' };

    expect(processFilamentSlots(values)).toEqual(new Set());
    expect(plateProcessFilamentSlots(values, [object({ enable_support: '1' })])).toEqual(new Set([2]));
  });

  it("an object's own support slot and raft count", () => {
    expect(
      plateProcessFilamentSlots({ enable_support: '0' }, [object({ enable_support: '1', support_filament: '3' })]),
    ).toEqual(new Set([3]));
    expect(
      plateProcessFilamentSlots({ enable_support: '0', support_interface_filament: '4' }, [object({ raft_layers: '2' })]),
    ).toEqual(new Set([4]));
  });

  it("a part's region picker counts over its object", () => {
    expect(plateProcessFilamentSlots({ enable_support: '0' }, [object({}, [{ wall_filament: '2' }])])).toEqual(
      new Set([2]),
    );
    expect(
      plateProcessFilamentSlots({ enable_support: '0' }, [object({ wall_filament: '2' }, [{ wall_filament: '3' }])]),
    ).toEqual(new Set([2, 3]));
  });

  it('every object on the plate counts', () => {
    expect(
      plateProcessFilamentSlots({ enable_support: '0', support_filament: '2' }, [
        object({}),
        object({ enable_support: '1' }),
      ]),
    ).toEqual(new Set([2]));
  });

  it("the slice's own slots count beside the objects'", () => {
    const values = { enable_support: '1', support_filament: '2' };

    expect(plateProcessFilamentSlots(values, [object({ enable_support: '0' })])).toEqual(new Set([2]));
    expect(plateProcessFilamentSlots(values, [])).toEqual(new Set([2]));
  });
});

// Older key names both slicers read as the current ones (backend `threemf_tools.normalise_slot_keys`).
describe('normaliseSlotKeys', () => {
  it('takes the current name, and a current name wins', () => {
    expect(normaliseSlotKeys({ support_material_extruder: '3', enable_wipe_tower: '1' })).toEqual({
      support_filament: '3',
      enable_prime_tower: '1',
    });
    expect(normaliseSlotKeys({ support_material_extruder: '3', support_filament: '2' })).toEqual({ support_filament: '2' });
  });

  it("reads OrcaSlicer's own older region names' 1 as the object's filament", () => {
    expect(normaliseSlotKeys({ outer_wall_filament: '1', inner_wall_filament: '4' })).toEqual({
      outer_wall_filament_id: '0',
      inner_wall_filament_id: '4',
    });
    expect(normaliseSlotKeys({ perimeter_extruder: '1' })).toEqual({ wall_filament: '1' });
  });

  it('counts an older name in the slot count', () => {
    expect(processFilamentSlots({ enable_support: '1', support_material_interface_extruder: '4' })).toEqual(new Set([4]));
  });
});

describe('the prime tower', () => {
  it('counts its slot while the tower prints', () => {
    expect(processFilamentSlots({ enable_prime_tower: '1', wipe_tower_filament: ['3'] })).toEqual(new Set([3]));
    expect(processFilamentSlots({ enable_prime_tower: '0', wipe_tower_filament: '3' })).toEqual(new Set());
    expect(processFilamentSlots({ enable_wipe_tower: '1', wipe_tower_extruder: '3' })).toEqual(new Set([3]));
  });
});

// #1881: what the slice carries from a file with supports on over the picked preset.
describe('withSupportCarry', () => {
  const preset = { enable_support: '0', support_filament: '0', wall_loops: '2' };
  const carry = { enable_support: '1', support_filament: '3' };
  const offered = [{ key: 'enable_support', value: '1', printer_coupled: false }];

  it("lays the file's support settings over the preset", () => {
    expect(withSupportCarry(preset, carry, [], undefined)).toEqual({ ...preset, ...carry });
  });

  it("leaves out a key unticked among the designer's, keeps a ticked one", () => {
    expect(withSupportCarry(preset, carry, offered, new Set())).toEqual({ ...preset, support_filament: '3' });
    expect(withSupportCarry(preset, carry, offered, new Set(['enable_support']))).toEqual({ ...preset, ...carry });
  });

  it('is nothing to lay while the preset is not known', () => {
    expect(withSupportCarry(undefined, carry, [], undefined)).toBeUndefined();
    expect(withSupportCarry(preset, undefined, [], undefined)).toBe(preset);
  });
});
