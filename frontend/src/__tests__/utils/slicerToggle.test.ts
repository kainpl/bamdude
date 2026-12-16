// @vitest-environment node
import { describe, it, expect } from 'vitest';

import processSchema from '../../data/slicer/orcaslicer/process-schema.json';
import processToggles from '../../data/slicer/orcaslicer/process-toggle-rules.json';
import processTree from '../../data/slicer/orcaslicer/process-ui-tree.json';
import studioSchemaJson from '../../data/slicer/bambu_studio/process-schema.json';
import studioTogglesJson from '../../data/slicer/bambu_studio/process-toggle-rules.json';
import studioTreeJson from '../../data/slicer/bambu_studio/process-ui-tree.json';
import { disabledKeys, makeConfigReader, offeredChoices, toggleStates, type ToggleRules } from '../../lib/slicerToggle';
import type { ProcessSchema, ProcessUiTree, SettingValue } from '../../types/slicerSettings';

const schema = processSchema as unknown as ProcessSchema;
const tree = processTree as unknown as ProcessUiTree;
const toggles = processToggles as ToggleRules;
const studioSchema = studioSchemaJson as unknown as ProcessSchema;
const studioTree = studioTreeJson as unknown as ProcessUiTree;
const studioToggles = studioTogglesJson as ToggleRules;

const disabled = (settings: Record<string, SettingValue>) => disabledKeys(settings, schema, toggles);
const studio = (settings: Record<string, SettingValue>) => toggleStates(settings, studioSchema, studioToggles);

describe('makeConfigReader', () => {
  it('falls back to the schema default when the user has set nothing', () => {
    expect(makeConfigReader({}, schema).get('wall_loops')).toBe(2);
  });

  it('prefers a user value over the default', () => {
    expect(makeConfigReader({ wall_loops: 5 }, schema).get('wall_loops')).toBe(5);
  });

  it('reads the first entry of a per-extruder vector option', () => {
    // default_acceleration is coFloats with a default of [500].
    expect(makeConfigReader({}, schema).get('default_acceleration')).toBe(500);
  });

  it('treats an empty string as unset so a cleared input falls back to the default', () => {
    expect(makeConfigReader({ wall_loops: '' }, schema).get('wall_loops')).toBe(2);
  });
});

describe('disabledKeys', () => {
  it('disables wall-dependent options when there are no walls', () => {
    // have_perimeters = config->opt_int("wall_loops") > 0
    const off = disabled({ wall_loops: 0 });
    expect(off.has('seam_position')).toBe(true);
    expect(off.has('detect_thin_wall')).toBe(true);
  });

  it('leaves wall-dependent options enabled at the default wall count', () => {
    const off = disabled({});
    expect(off.has('seam_position')).toBe(false);
  });

  it('parses a percent value when deciding an infill condition', () => {
    // have_infill = config->option<ConfigOptionPercent>("sparse_infill_density")->value > 0
    expect(disabled({ sparse_infill_density: '0%' }).has('sparse_infill_pattern')).toBe(true);
    expect(disabled({ sparse_infill_density: '15%' }).has('sparse_infill_pattern')).toBe(false);
  });

  it('resolves a local that is defined in terms of other locals', () => {
    // have_support_material = config->opt_bool("enable_support") || have_raft,
    // and have_raft = config->opt_int("raft_layers") > 0.
    expect(disabled({ enable_support: false, raft_layers: 0 }).has('support_style')).toBe(true);
    expect(disabled({ enable_support: false, raft_layers: 3 }).has('support_style')).toBe(false);
    expect(disabled({ enable_support: true, raft_layers: 0 }).has('support_style')).toBe(false);
  });

  it('matches a C++ enumerator against the option value it serialises to', () => {
    // has_ironing = config->opt_enum<IroningType>("ironing_type") != IroningType::NoIroning
    // The enumerator is `NoIroning`; the config value is "no ironing".
    expect(disabled({ ironing_type: 'no ironing' }).has('ironing_flow')).toBe(true);
    expect(disabled({ ironing_type: 'top' }).has('ironing_flow')).toBe(false);
  });

  it('reads an enumerator in a local as the value the slicer writes for it', () => {
    // support_is_organic tests `smsTreeOrganic`, which support_style spells
    // "organic": the extractor writes the enumerator as that value.
    const tree = { enable_support: true, support_type: 'tree(auto)' };
    expect(disabled({}).has('tree_support_branch_angle_organic')).toBe(true);
    expect(disabled({ ...tree, support_style: 'organic' }).has('tree_support_branch_angle_organic')).toBe(false);
    expect(disabled({ ...tree, support_style: 'tree_slim' }).has('tree_support_branch_angle_organic')).toBe(true);
  });

  it("expands a helper the slicer writes as a lambda where it is called", () => {
    // auto is_centered_pattern = [](InfillPattern p) { return … ipArchimedeanChords … };
    // is_top_centered = is_centered_pattern(<top_surface_pattern>).
    expect(disabled({ top_surface_pattern: 'monotonicline' }).has('center_of_surface_pattern')).toBe(true);
    expect(disabled({ top_surface_pattern: 'archimedeanchords' }).has('center_of_surface_pattern')).toBe(false);
  });

  it('only ever reports keys that exist in the schema', () => {
    for (const key of disabled({})) expect(schema[key]).toBeDefined();
  });

});

describe("Bambu Studio's rules", () => {
  it('hides the jerk lines for a Bambu Lab printer, as Studio does', () => {
    // `if (is_BBL_Printer) toggle_line(<jerk>, false)`: BamDude slices for Bambu Lab printers only.
    const { off, hidden } = studio({ default_jerk: 9 });
    for (const key of ['default_jerk', 'outer_wall_jerk', 'travel_jerk']) {
      expect(off.has(key)).toBe(true);
      expect(hidden.has(key)).toBe(true);
    }
  });

  it('greys a field out where Studio greys it, and hides a line where Studio hides it', () => {
    // toggle_field("support_type", have_support_material) vs
    // toggle_line("sparse_infill_pattern", have_infill).
    const noSupport = studio({ enable_support: false, raft_layers: 0 });
    expect(noSupport.off.has('support_type')).toBe(true);
    expect(noSupport.hidden.has('support_type')).toBe(false);
    const noInfill = studio({ sparse_infill_density: '0%' });
    expect(noInfill.hidden.has('sparse_infill_pattern')).toBe(true);
    expect(studio({ sparse_infill_density: '15%' }).off.has('sparse_infill_pattern')).toBe(false);
  });

  it('reads an enumerator as the value Studio writes for it', () => {
    // is_locked_zig = sparse_infill_pattern == ipLockedZag, written "lockedzag".
    expect(studio({ sparse_infill_pattern: 'cubic' }).off.has('skin_infill_density')).toBe(true);
    expect(studio({ sparse_infill_pattern: 'lockedzag' }).off.has('skin_infill_density')).toBe(false);
  });

  it('lets the later toggle of an option decide, as Studio applies them', () => {
    // prime_tower_width: toggle_line(have_prime_tower) hides it with no tower;
    // a later toggle_field(!have_rib_wall) greys it while the rib wall is on.
    expect(studio({ enable_prime_tower: false }).hidden.has('prime_tower_width')).toBe(true);
    const ribbed = studio({ enable_prime_tower: true, prime_tower_rib_wall: true });
    expect(ribbed.off.has('prime_tower_width')).toBe(true);
    expect(ribbed.hidden.has('prime_tower_width')).toBe(false);
    expect(studio({ enable_prime_tower: true, prime_tower_rib_wall: false }).off.has('prime_tower_width')).toBe(false);
  });

  it("hides the Klipper-only lines, as Studio does for every Bambu Lab printer's marlin flavour", () => {
    // `if (gcflavor != gcfKlipper) toggle_line(accel_to_decel…, false)`, `toggle_line("exclude_object", gcflavor == gcfKlipper)`.
    expect(studioToggles.locals.gcflavor).toBe('"marlin"');
    const { hidden } = studio({});
    for (const key of ['accel_to_decel_enable', 'accel_to_decel_factor', 'exclude_object']) expect(hidden.has(key), key).toBe(true);
  });

  it('reads the support gap a multi-diameter project replaces as unknown, never as the preset alone', () => {
    // `top_z_distance = project_gap;` inside `if (is_global_config && multi_nozzle_diameter_mode_enabled(…))`.
    expect(studioToggles.locals.top_z_distance__2).toEqual({
      if: expect.stringContaining('multi_nozzle_diameter_mode_enabled'),
      then: 'project_gap',
      else: 'top_z_distance',
    });
    // With a raft, raft_contact_distance hides only for soluble supports; the gap is not known, so it stays.
    const raft = { raft_layers: 2, enable_support: true, support_top_z_distance: 0 };
    expect(studio(raft).hidden.has('raft_contact_distance')).toBe(false);
  });
});

describe("OrcaSlicer's rules for a Bambu Lab printer", () => {
  const orca = (settings: Record<string, SettingValue>) => toggleStates(settings, schema, toggles);

  it("hides the Klipper and Marlin 2 lines a Bambu Lab printer's marlin flavour has no use for", () => {
    const { hidden } = orca({ exclude_object: true });
    for (const key of ['accel_to_decel_enable', 'accel_to_decel_factor', 'exclude_object_tolerance', 'default_junction_deviation']) {
      expect(hidden.has(key), key).toBe(true);
    }
  });

  it('reads a local the source assigns under a condition that does not hold as its first value', () => {
    // `is_belt_tilted = …` only `if (is_belt_printer && …)`: a Bambu Lab printer is no belt printer.
    expect(toggles.locals.is_belt_tilted__2).toMatchObject({ else: 'is_belt_tilted' });
    expect(orca({ brim_type: 'outer_only', brim_width: 5 }).off.has('brim_use_efc_outline')).toBe(false);
  });
});

describe('conditional locals', () => {
  const rules = (local: ToggleRules['locals'][string]): ToggleRules => ({
    locals: { x: local },
    rules: [{ fields: ['wall_loops'], enable_if: 'x == 1' }],
  });
  const off = (local: ToggleRules['locals'][string], settings: Record<string, SettingValue> = {}) =>
    disabledKeys(settings, schema, rules(local)).has('wall_loops');

  it('takes the new value while the condition holds and the old one when it does not', () => {
    const local = { if: 'config->opt_bool("enable_support")', then: '1', else: '2' };
    expect(off(local, { enable_support: true })).toBe(false);
    expect(off(local, { enable_support: false })).toBe(true);
  });

  it('is unknown under an unknown condition unless both values agree', () => {
    expect(off({ if: 'unknown_call(app)', then: '1', else: '2' })).toBe(false);
    expect(off({ if: 'unknown_call(app)', then: '2', else: '2' })).toBe(true);
  });
});

describe('offeredChoices', () => {
  it.each([
    ['Bambu Studio', studioSchema, studioToggles],
    ['OrcaSlicer', schema, toggles],
  ] as const)('%s offers tree styles for tree supports and grid and snug for normal ones', (_name, options, rules) => {
    const tree = offeredChoices({ support_type: 'tree(auto)' }, options, rules).get('support_style');
    expect(tree).toContain('tree_slim');
    expect(tree).not.toContain('snug');
    expect(offeredChoices({ support_type: 'normal(auto)' }, options, rules).get('support_style')).toEqual(['default', 'grid', 'snug']);
  });

  it('OrcaSlicer offers no cone wipe tower wall on a Bambu Lab printer, as its tab does', () => {
    expect(offeredChoices({}, schema, toggles).get('wipe_tower_wall_type')).toEqual(['rectangle', 'rib']);
  });

  it('OrcaSlicer offers «Leading edge only» brims only on a belt printer, which no Bambu Lab printer is', () => {
    const brims = offeredChoices({}, schema, toggles).get('brim_type');
    expect(brims).not.toContain('leading_edge_only');
    expect(brims).toEqual(schema.brim_type.enum_values?.filter((v) => v !== 'leading_edge_only'));
  });

  it('Bambu Studio narrows no other field', () => {
    expect([...offeredChoices({}, studioSchema, studioToggles).keys()]).toEqual(['support_style']);
  });
});

describe.each([
  ['OrcaSlicer', schema, tree, toggles],
  ['Bambu Studio', studioSchema, studioTree, studioToggles],
] as const)('%s process data', (_name, options, pages, rules) => {
  it('names only options it defines, in its tab and in its rules', () => {
    for (const page of pages) {
      for (const group of page.groups) for (const key of group.options) expect(options[key], key).toBeDefined();
    }
    for (const rule of rules.rules) for (const key of rule.fields) expect(options[key], key).toBeDefined();
  });

  it('decides most of its rules rather than failing open on nearly all', () => {
    // Guards against a parser regression that silently degrades to "enable
    // everything" — which would still pass every other assertion here. The
    // rest need settings these probes don't touch.
    const probes: Array<Record<string, SettingValue>> = [
      {},
      {
        wall_loops: 0, sparse_infill_density: '0%', enable_support: false, raft_layers: 0,
        spiral_mode: false, skirt_loops: 0, enable_prime_tower: false,
        top_shell_layers: 0, bottom_shell_layers: 0, infill_combination: false,
      },
      { enable_support: true, enable_prime_tower: true, ironing_type: 'top', fuzzy_skin: 'external' },
    ];
    const off = probes.map((p) => disabledKeys(p, options, rules));
    const decided = rules.rules.filter((rule) => rule.fields.some((f) => off.some((o) => o.has(f))));
    expect(decided.length).toBeGreaterThanOrEqual(Math.floor(rules.rules.length * 0.6));
  });
});

describe('vendored process schema', () => {
  // The extractor reads defaults and bounds out of C++ initialisers, so float
  // literals arrive in source form — `0.`, `0.3f`, `100.%`, and `0.f` split
  // into [0, "f"]. Rendering those verbatim put a column of "0." in the Line
  // width group. scripts/extract_slicer_process_schema.py normalises them;
  // this guards a regeneration that drops that step.
  const LITERAL_ARTEFACT = /^-?[\d]*\.$|\.%$|^-?[\d.]+f$/;

  const offenders = (field: 'default' | 'min' | 'max') =>
    [...Object.entries(schema), ...Object.entries(studioSchema)]
      .filter(([, opt]) => {
        const v = opt[field];
        if (Array.isArray(v)) return v.some((x) => x === 'f');
        return typeof v === 'string' && LITERAL_ARTEFACT.test(v);
      })
      .map(([key]) => `${key}.${field}`);

  it.each(['default', 'min', 'max'] as const)('carries no C++ literal artefacts in %s', (field) => {
    expect(offenders(field)).toEqual([]);
  });

  it('renders the line-width defaults as plain numbers', () => {
    // The reported symptom: every field in this group showed "0."
    for (const key of ['line_width', 'outer_wall_line_width', 'inner_wall_line_width', 'support_line_width']) {
      expect(schema[key].default).toBe('0');
    }
    expect(schema.bridge_line_width.default).toBe('100%');
  });

  it('keeps every option the UI tree references', () => {
    // A trim that drops a referenced key renders a control with no type,
    // label or default.
    for (const page of tree) {
      for (const group of page.groups) {
        for (const key of group.options) expect(schema[key]).toBeDefined();
      }
    }
  });
});
