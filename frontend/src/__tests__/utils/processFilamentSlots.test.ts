import { describe, expect, it } from 'vitest';
import {
  effectiveProcessValues,
  normaliseSlotKeys,
  offersMixes,
  plateProcessFilamentSlots,
  processFilamentSlots,
  withMixComponents,
  withSupportCarry,
} from '../../utils/processFilamentSlots';
import type { MixedFilament } from '../../types/plates';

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
    expect(withSupportCarry(preset, carry, [])).toEqual({ ...preset, ...carry });
  });

  it("leaves out every key offered among the designer's: the slice carries it only when it is sent", () => {
    expect(withSupportCarry(preset, carry, offered)).toEqual({ ...preset, support_filament: '3' });
  });

  it('is nothing to lay while the preset is not known', () => {
    expect(withSupportCarry(undefined, carry, [])).toBeUndefined();
    expect(withSupportCarry(preset, undefined, [])).toBe(preset);
  });
});

// G01·Н §6, §9: a mix a process setting prints with is printed by its components, and the dialog
// lays the slots of its own settings out by the project's recipes as the slice does.
describe('the mixes the process settings print with', () => {
  const mix = (slot: number, components: number[]): MixedFilament => ({
    slot,
    type: 'PLA',
    colour: '#808080',
    components,
    ratios: components.map(() => 1 / components.length),
    gradient: null,
    curve: '',
    per_part: false,
  });
  const mixes = [mix(4, [2, 3]), mix(5, [1, 3])];

  it("adds a mix's components when a support key prints it", () => {
    expect(plateProcessFilamentSlots({ enable_support: '1', support_interface_filament: '4' }, [], mixes)).toEqual(
      new Set([4, 2, 3]),
    );
  });

  it('adds no component of a mix nothing prints', () => {
    expect(plateProcessFilamentSlots({ wall_filament: '1' }, [], mixes)).toEqual(new Set([1]));
  });

  it("adds the components of a mix an object's own value prints", () => {
    const objects = [{ own: { sparse_infill_filament: '5' }, parts: [] }];
    expect(plateProcessFilamentSlots({}, objects, mixes)).toEqual(new Set([5, 1, 3]));
  });

  it('lays out any slot set by the recipes, and none without them', () => {
    expect(withMixComponents(new Set([1, 4]), mixes)).toEqual(new Set([1, 4, 2, 3]));
    expect(withMixComponents(new Set([4]), undefined)).toEqual(new Set([4]));
  });
});

// G01·Н §9: the slot choices offer a mix where the slicer's own GUI does.
describe('offersMixes', () => {
  it("offers a mix in Bambu Studio's slot keys, never for its prime tower", () => {
    for (const key of ['support_filament', 'support_interface_filament', 'wall_filament', 'sparse_infill_filament', 'solid_infill_filament']) {
      expect(offersMixes('bambu_studio', key)).toBe(true);
    }
    expect(offersMixes('bambu_studio', 'wipe_tower_filament')).toBe(false);
  });

  it('offers none in OrcaSlicer\'s support pair and prime tower, and one in its regions', () => {
    for (const key of ['support_filament', 'support_interface_filament', 'wipe_tower_filament']) {
      expect(offersMixes('orcaslicer', key)).toBe(false);
    }
    expect(offersMixes('orcaslicer', 'outer_wall_filament_id')).toBe(true);
    expect(offersMixes('orcaslicer', 'sparse_infill_filament_id')).toBe(true);
  });

  it('offers one only where both slicers do while the slicer is not known', () => {
    expect(offersMixes(null, 'wall_filament')).toBe(true);
    expect(offersMixes(null, 'support_filament')).toBe(false);
    expect(offersMixes(null, 'outer_wall_filament_id')).toBe(false);
  });
});
