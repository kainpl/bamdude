// @vitest-environment node
/**
 * What a slice is sent of the settings panel's values is worked out when it is
 * read, through the schema of the slicer that slices and against the baseline
 * it slices with – never a copy serialised at the last edit, which a change of
 * preset or of slicer would leave stale.
 */
import { describe, expect, it } from 'vitest';

import orcaSchemaJson from '../../data/slicer/orcaslicer/process-schema.json';
import studioSchemaJson from '../../data/slicer/bambu_studio/process-schema.json';
import { PERCENT_IN_ONE, fitsOption, notTaken, optionRefusal, overridesToSend, setUnderAfter, takenValues } from '../../lib/slicerSettings';
import type { ProcessSchema } from '../../types/slicerSettings';

const orca = orcaSchemaJson as unknown as ProcessSchema;
const studio = studioSchemaJson as unknown as ProcessSchema;

describe('overridesToSend', () => {
  it("serialises through the slicer's schema", () => {
    expect(overridesToSend({ sparse_infill_density: '35', enable_support: true }, studio)).toEqual({
      sparse_infill_density: '35%',
      enable_support: '1',
    });
  });

  it('sends nothing the baseline already says, and follows a changed baseline', () => {
    const values = { wall_loops: '3' };
    expect(overridesToSend(values, orca, { wall_loops: '2' })).toEqual({ wall_loops: '3' });
    // The preset picked since says 3: the same edit is no override any more.
    expect(overridesToSend(values, orca, { wall_loops: '3' })).toEqual({});
  });

  it('sends a slicer only the options it has, and keeps the rest for a switch back', () => {
    // staggered_inner_seams is OrcaSlicer's; Studio has no such option.
    const values = { staggered_inner_seams: true, wall_loops: '4' };
    expect(studio.staggered_inner_seams).toBeUndefined();
    expect(overridesToSend(values, studio)).toEqual({ wall_loops: '4' });
    expect(overridesToSend(values, orca)).toEqual({ staggered_inner_seams: '1', wall_loops: '4' });
  });

  it("sends a slicer no value it would read otherwise than it was set, and keeps them for a switch back", () => {
    // Set under OrcaSlicer: choices Studio does not have, a percent where
    // Studio takes millimetres, a per-extruder list where it takes one number.
    const values = {
      sparse_infill_pattern: 'rectilinear',
      line_width: '105%',
      ensure_vertical_shell_thickness: 'ensure_critical_only',
      seam_position: 'aligned_back',
      brim_type: 'painted',
      enable_arc_fitting: 'enabled',
      default_jerk: '8, 9',
    };
    expect(overridesToSend(values, studio)).toEqual({});
    expect(Object.keys(overridesToSend(values, orca)).sort()).toEqual(Object.keys(values).sort());
  });

  it('sends a value both slicers read alike to either', () => {
    const values = { sparse_infill_pattern: 'gyroid', line_width: '0.45', wall_loops: '3' };
    expect(overridesToSend(values, studio)).toEqual(values);
    expect(overridesToSend(values, orca)).toEqual(values);
  });

  it('sends a choice the slicers name alike for different things only to the slicer it was picked under', () => {
    // brim_ears: Bambu Studio's painted brim, OrcaSlicer's mouse ears.
    const values = { brim_type: 'brim_ears' };
    const underOrca = { brim_type: 'orcaslicer' as const };
    expect(overridesToSend(values, studio, undefined, { slicer: 'bambu_studio', setUnder: underOrca })).toEqual({});
    expect(overridesToSend(values, orca, undefined, { slicer: 'orcaslicer', setUnder: underOrca })).toEqual(values);
    const underStudio = { brim_type: 'bambu_studio' as const };
    expect(overridesToSend(values, studio, undefined, { slicer: 'bambu_studio', setUnder: underStudio })).toEqual(values);
    expect(takenValues(values, orca, { slicer: 'orcaslicer', setUnder: underStudio })).toEqual({});
  });

  it("sends a slicer no number outside its own range, which its command line refuses the whole slice for", () => {
    // Set under OrcaSlicer: a threshold of 0 (OrcaSlicer's "use the overlap
    // threshold"; Studio's range starts at 1), eight lines of infill (Studio
    // stops at 5), a 0 mm/s bridge speed is set under Studio (OrcaSlicer's starts at 1).
    expect(overridesToSend({ support_threshold_angle: '0', fill_multiline: '8' }, studio)).toEqual({});
    expect(overridesToSend({ support_threshold_angle: '0', fill_multiline: '8' }, orca)).toEqual({
      support_threshold_angle: '0',
      fill_multiline: '8',
    });
    expect(overridesToSend({ bridge_speed: '0' }, orca)).toEqual({});
    expect(overridesToSend({ bridge_speed: '0' }, studio)).toEqual({ bridge_speed: ['0'] });
    // A value typed outside the slicing slicer's own range is not sent either.
    expect(overridesToSend({ support_threshold_angle: '95' }, studio)).toEqual({});
  });

  it('sends a number the slicers read as different things only to the slicer it was set under', () => {
    // Support walls 0: Studio's infill-only support, OrcaSlicer's automatic count.
    const values = { tree_support_wall_count: '0', ironing_inset: '0.0' };
    const underOrca = { tree_support_wall_count: 'orcaslicer' as const, ironing_inset: 'orcaslicer' as const };
    expect(takenValues(values, studio, { slicer: 'bambu_studio', setUnder: underOrca })).toEqual({});
    expect(takenValues(values, orca, { slicer: 'orcaslicer', setUnder: underOrca })).toEqual(values);
    // Any other count is one count in both.
    expect(takenValues({ tree_support_wall_count: '2' }, studio, { slicer: 'bambu_studio', setUnder: underOrca })).toEqual({
      tree_support_wall_count: '2',
    });
  });
});

describe('notTaken', () => {
  it('says why: the form, the range with its bounds, or another meaning under the other slicer', () => {
    expect(notTaken(studio, 'sparse_infill_pattern', 'rectilinear')).toEqual({ reason: 'form' });
    expect(notTaken(studio, 'support_threshold_angle', '0')).toEqual({ reason: 'range', min: 1, max: 90 });
    expect(notTaken(studio, 'top_color_penetration_layers', '0')).toEqual({ reason: 'range', min: 1, max: undefined });
    expect(notTaken(orca, 'raft_first_layer_expansion', '-1')).toEqual({ reason: 'range', min: 0, max: undefined });
    expect(notTaken(studio, 'tree_support_wall_count', '0', { slicer: 'bambu_studio', setUnder: { tree_support_wall_count: 'orcaslicer' } })).toEqual({
      reason: 'meaning',
    });
    expect(notTaken(studio, 'tree_support_wall_count', '0', { slicer: 'bambu_studio', setUnder: { tree_support_wall_count: 'bambu_studio' } })).toBeNull();
    expect(notTaken(studio, 'no_such_option', '1')).toEqual({ reason: 'form' });
  });

  it('holds a value to the bound the slicer’s validate refuses the slice below, besides the range', () => {
    for (const schema of [studio, orca]) {
      // A layer height of 0 is in the definition's range, and `validate` refuses it.
      expect(optionRefusal(schema.layer_height, '0')).toEqual({ reason: 'range', min: 0, max: undefined, minExclusive: true });
      expect(optionRefusal(schema.layer_height, '0.08')).toBeNull();
      expect(optionRefusal(schema.bridge_flow, '0')).toEqual({ reason: 'range', min: 0, max: 2, minExclusive: true });
      expect(optionRefusal(schema.bridge_flow, '0.9')).toBeNull();
      // The definition sets no lower bound; `validate` refuses a negative height.
      expect(optionRefusal(schema.skirt_height, '-1')).toEqual({ reason: 'range', min: 0, max: 10000 });
      expect(optionRefusal(schema.skirt_height, '0')).toBeNull();
    }
    expect(overridesToSend({ layer_height: '0', wall_loops: '3' }, studio)).toEqual({ wall_loops: '3' });
  });

  it('checks each part of a list against the range', () => {
    expect(optionRefusal(orca.bridge_speed, '25, 0')).toEqual({ reason: 'range', min: 1, max: undefined });
    expect(optionRefusal(orca.bridge_speed, '25, 30')).toBeNull();
    expect(optionRefusal(orca.bridge_speed, '25, x')).toEqual({ reason: 'form' });
  });
});

describe('setUnderAfter', () => {
  it("sets a changed value under the panel's slicer and keeps the slicer of one that stands", () => {
    const before = { brim_type: 'brim_ears', wall_loops: '3' };
    const setUnder = { brim_type: 'orcaslicer' as const, wall_loops: 'orcaslicer' as const };
    expect(setUnderAfter(setUnder, before, { ...before, wall_loops: '4' }, 'bambu_studio', 'wall_loops')).toEqual({
      brim_type: 'orcaslicer',
      wall_loops: 'bambu_studio',
    });
  });

  it("sets a value under the panel's slicer when a person sets it again, unchanged", () => {
    const before = { brim_type: 'brim_ears' };
    expect(setUnderAfter({ brim_type: 'orcaslicer' }, before, before, 'bambu_studio', 'brim_type')).toEqual({ brim_type: 'bambu_studio' });
    expect(setUnderAfter({ brim_type: 'orcaslicer' }, before, before, 'bambu_studio')).toEqual({ brim_type: 'orcaslicer' });
  });

  it('forgets the slicer of a value that is reset', () => {
    expect(setUnderAfter({ brim_type: 'orcaslicer' }, { brim_type: 'brim_ears' }, {}, 'bambu_studio', 'brim_type')).toEqual({});
  });
});

describe('fitsOption', () => {
  it('takes a number only as the option reads one', () => {
    expect(fitsOption(studio.wall_loops, '3')).toBe(true);
    expect(fitsOption(studio.wall_loops, '2.5')).toBe(false);
    // The slicer's `iss >> int` reads these as 1 and 3: only a whole number in its own form is taken.
    expect(fitsOption(studio.wall_loops, '1e3')).toBe(false);
    expect(fitsOption(studio.wall_loops, '3.0')).toBe(false);
    expect(fitsOption(studio.line_width, '0.42')).toBe(true);
    expect(fitsOption(studio.line_width, '105%')).toBe(false);
    expect(fitsOption(orca.line_width, '105%')).toBe(true);
    // A percent is held to the range as its number, as the slicer holds it.
    expect(fitsOption(orca.line_width, '1500%')).toBe(false);
    expect(fitsOption(studio.sparse_infill_density, '20')).toBe(true);
    expect(fitsOption(studio.sparse_infill_density, '20%')).toBe(true);
    expect(fitsOption(studio.sparse_infill_density, 'abc')).toBe(false);
  });

  it('takes a switch as on or off, and a choice only among its own', () => {
    expect(fitsOption(studio.enable_arc_fitting, true)).toBe(true);
    expect(fitsOption(studio.enable_arc_fitting, '0')).toBe(true);
    expect(fitsOption(studio.enable_arc_fitting, 'enabled')).toBe(false);
    expect(fitsOption(orca.enable_arc_fitting, true)).toBe(false);
    expect(fitsOption(studio.seam_position, 'aligned')).toBe(true);
    expect(fitsOption(studio.seam_position, 'aligned_back')).toBe(false);
  });

  it("takes a per-extruder list only of values its element takes", () => {
    expect(fitsOption(orca.default_jerk, '8, 9')).toBe(true);
    expect(fitsOption(orca.default_jerk, ['8', '9'])).toBe(true);
    expect(fitsOption(orca.default_jerk, '8, 9%')).toBe(false);
    expect(fitsOption(studio.default_jerk, ['8'])).toBe(true);
    expect(fitsOption(studio.default_jerk, ['8', '9'])).toBe(false);
  });
});

describe('a value keeps its meaning across the slicers', () => {
  it('every option the slicers share that reads a bare number as a percent in one and an amount in the other is named', () => {
    // fitsOption cannot tell `20` meant 20 % from `20` meant 20 mm: such a pair
    // needs the value's slicer, as a choice named alike does (PERCENT_IN_ONE).
    const percent = (type: string) => type === 'coPercent';
    const amount = (type: string) => !percent(type) && type !== 'coEnum' && type !== 'coBool' && type !== 'coBools' && type !== 'coString';
    const crossed = Object.keys(studio).filter(
      (key) => orca[key] && ((percent(studio[key].type) && amount(orca[key].type)) || (amount(studio[key].type) && percent(orca[key].type))),
    );
    expect(crossed.sort()).toEqual([...PERCENT_IN_ONE].sort());
  });

  it('sends a bare number of such an option only to the slicer it was set under, and a percent to both', () => {
    for (const key of PERCENT_IN_ONE) {
      const underOrca = { slicer: 'bambu_studio' as const, setUnder: { [key]: 'orcaslicer' as const } };
      expect(notTaken(studio, key, '40', underOrca), key).toEqual({ reason: 'meaning' });
      expect(notTaken(studio, key, '40%', underOrca), key).toBeNull();
      expect(notTaken(orca, key, '40', { slicer: 'orcaslicer', setUnder: { [key]: 'orcaslicer' } }), key).toBeNull();
    }
  });
});
