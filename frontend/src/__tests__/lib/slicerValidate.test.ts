/**
 * What the slicer's `validate` refuses of a combination, and what a slice is
 * sent once every value is judged (`settleSlice`).
 *
 * Both command lines run `validate` on every slice and exit on any message, so
 * a value the panel or the file's own settings brings into a refused
 * combination is held back as an out-of-range value is; what the preset brings
 * alone is said. The checks here are the shapes the extractor writes for Bambu
 * Studio and OrcaSlicer; the committed rules hold them (last block).
 */
import { describe, expect, it } from 'vitest';

import { conflictFix, settleSlice, validateConflicts } from '../../lib/slicerValidate';
import type { SliceInputs } from '../../lib/slicerValidate';
import type { DesignOverride } from '../../types/plates';
import type { ProcessSchema, ValidateCheck } from '../../types/slicerSettings';
import bsRules from '../../data/slicer/bambu_studio/process-toggle-rules.json';
import orcaRules from '../../data/slicer/orcaslicer/process-toggle-rules.json';
import bsSchema from '../../data/slicer/bambu_studio/process-schema.json';
import orcaSchema from '../../data/slicer/orcaslicer/process-schema.json';

const schema: ProcessSchema = {
  spiral_mode: { type: 'coBool', mode: 'simple', label: 'Spiral vase', default: false },
  wall_loops: { type: 'coInt', mode: 'simple', label: 'Wall loops', default: 2, min: 0, max: 1000 },
  top_shell_layers: { type: 'coInt', mode: 'simple', label: 'Top shell layers', default: 3, min: 0 },
  sparse_infill_density: { type: 'coPercent', mode: 'simple', label: 'Sparse infill density', default: '15%', min: 0, max: 100 },
  enable_support: { type: 'coBool', mode: 'simple', label: 'Enable support', default: false },
  sparse_infill_pattern: {
    type: 'coEnum',
    mode: 'simple',
    label: 'Sparse infill pattern',
    default: 'grid',
    enum_values: ['zig-zag', 'grid', 'gyroid', 'monotonic'],
  },
  top_surface_pattern: {
    type: 'coEnum',
    mode: 'simple',
    label: 'Top surface pattern',
    default: 'monotonic',
    enum_values: ['zig-zag', 'monotonic'],
  },
  line_width: { type: 'coFloatOrPercent', mode: 'advanced', label: 'Default', default: '0.42' },
  bridge_line_width: { type: 'coFloatOrPercent', mode: 'advanced', label: 'Bridge', default: '0.4' },
  layer_height: { type: 'coFloat', mode: 'simple', label: 'Layer height', default: 0.2, validate_min: { value: 0, exclusive: true } },
  brim_type: { type: 'coEnum', mode: 'simple', label: 'Brim type', default: 'auto_brim', enum_values: ['auto_brim', 'brim_ears', 'no_brim'] },
};

const SPIRAL: ValidateCheck = {
  kind: 'requires',
  when: 'spiral_mode',
  refuses: [
    { key: 'wall_loops', op: '!=', value: 1 },
    { key: 'sparse_infill_density', op: '>', value: 0 },
    { key: 'top_shell_layers', op: '>', value: 0 },
    { key: 'enable_support', op: 'true' },
  ],
};
const FULL: ValidateCheck = {
  kind: 'full_density_pattern',
  density: 'sparse_infill_density',
  at: 100,
  patterns_of: 'top_surface_pattern',
  pattern: 'sparse_infill_pattern',
  fix: 'zig-zag',
};
const WIDTHS_BS: ValidateCheck = {
  kind: 'line_width',
  keys: ['line_width', 'bridge_line_width'],
  times_largest_nozzle: 2.5,
  percent_of_largest_nozzle: false,
};
const WIDTHS_ORCA: ValidateCheck = {
  kind: 'line_width',
  keys: ['line_width', 'bridge_line_width'],
  times_largest_nozzle: 5,
  smallest_nozzle: ['bridge_line_width'],
  percent_of_largest_nozzle: true,
};

function settle(over: Partial<SliceInputs> = {}) {
  return settleSlice({
    schema,
    checks: [SPIRAL, FULL],
    values: {},
    baseline: { wall_loops: '2', top_shell_layers: '3', sparse_infill_density: '15%', enable_support: '0', spiral_mode: '0' },
    baselineKnown: true,
    origin: { slicer: 'bambu_studio' },
    design: { offered: [], selected: new Set(), slicer: null },
    ...over,
  });
}

describe('validateConflicts', () => {
  it('reads the spiral vase’s needs, each with the value that meets it', () => {
    const [conflict] = validateConflicts({ spiral_mode: true }, schema, [SPIRAL]);
    expect(conflict).toEqual({
      kind: 'requires',
      keys: ['spiral_mode', 'wall_loops', 'sparse_infill_density', 'top_shell_layers'],
      when: 'spiral_mode',
      needs: [
        { key: 'wall_loops', value: '1' },
        { key: 'sparse_infill_density', value: '0%' },
        { key: 'top_shell_layers', value: '0' },
      ],
    });
    expect(conflictFix(conflict)).toEqual({ wall_loops: '1', sparse_infill_density: '0%', top_shell_layers: '0' });
  });

  it('refuses nothing while the spiral vase is off, or once its needs are met', () => {
    expect(validateConflicts({ wall_loops: '3' }, schema, [SPIRAL])).toEqual([]);
    expect(
      validateConflicts(
        { spiral_mode: '1', wall_loops: '1', sparse_infill_density: '0%', top_shell_layers: '0', enable_support: false },
        schema,
        [SPIRAL],
      ),
    ).toEqual([]);
  });

  it('asks a switch to be off', () => {
    const [conflict] = validateConflicts(
      { spiral_mode: true, wall_loops: 1, sparse_infill_density: '0%', top_shell_layers: 0, enable_support: '1' },
      schema,
      [SPIRAL],
    );
    expect(conflict.keys).toEqual(['spiral_mode', 'enable_support']);
    expect(conflictFix(conflict)).toEqual({ enable_support: false });
  });

  it('refuses a 100 % density with a pattern the top surface does not take, and names the slicer’s own fix', () => {
    const [conflict] = validateConflicts({ sparse_infill_density: '100%', sparse_infill_pattern: 'gyroid' }, schema, [FULL]);
    expect(conflict).toEqual({
      kind: 'full_density_pattern',
      keys: ['sparse_infill_density', 'sparse_infill_pattern'],
      pattern: 'gyroid',
      fix: 'zig-zag',
    });
    expect(conflictFix(conflict)).toEqual({ sparse_infill_pattern: 'zig-zag' });
    expect(validateConflicts({ sparse_infill_density: '100%', sparse_infill_pattern: 'monotonic' }, schema, [FULL])).toEqual([]);
    expect(validateConflicts({ sparse_infill_density: '99%', sparse_infill_pattern: 'gyroid' }, schema, [FULL])).toEqual([]);
  });

  it('holds Bambu Studio’s widths to 2.5 times the largest nozzle, and leaves a percent it does not read as one', () => {
    expect(validateConflicts({ line_width: '1.01' }, schema, [WIDTHS_BS], [0.4])).toEqual([
      { kind: 'line_width', keys: ['line_width'], max: 1, nozzle: 0.4, smallest: false },
    ]);
    expect(validateConflicts({ line_width: '1' }, schema, [WIDTHS_BS], [0.4])).toEqual([]);
    expect(validateConflicts({ line_width: '400%' }, schema, [WIDTHS_BS], [0.4])).toEqual([]);
    // A larger nozzle on a two-nozzle printer is the one the width is held to.
    expect(validateConflicts({ line_width: '1.2' }, schema, [WIDTHS_BS], [0.4, 0.6])).toEqual([]);
  });

  it('holds OrcaSlicer’s bridge to the smallest nozzle and reads a percent of the largest', () => {
    expect(validateConflicts({ bridge_line_width: '0.45' }, schema, [WIDTHS_ORCA], [0.4, 0.6])).toEqual([
      { kind: 'line_width', keys: ['bridge_line_width'], max: 0.4, nozzle: 0.4, smallest: true },
    ]);
    expect(validateConflicts({ line_width: '510%' }, schema, [WIDTHS_ORCA], [0.4])).toEqual([
      { kind: 'line_width', keys: ['line_width'], max: 2, nozzle: 0.4, smallest: false },
    ]);
    expect(validateConflicts({ line_width: '500%' }, schema, [WIDTHS_ORCA], [0.4])).toEqual([]);
  });

  it('judges no width while the printer’s nozzles are unknown', () => {
    expect(validateConflicts({ line_width: '9' }, schema, [WIDTHS_BS])).toEqual([]);
    expect(validateConflicts({ line_width: '9' }, schema, [WIDTHS_BS], [])).toEqual([]);
  });
});

describe('settleSlice', () => {
  it('holds back a panel value in a refused combination, and the slice runs with the preset’s', () => {
    const s = settle({ values: { spiral_mode: true, wall_loops: '4' } });
    expect([...s.held].sort()).toEqual(['spiral_mode', 'wall_loops']);
    expect(s.sent).toEqual({});
    expect(s.effective.spiral_mode).toBe('0');
    expect(s.effective.wall_loops).toBe('2');
    expect(s.remaining).toEqual([]);
  });

  it('sends the values once the combination is met', () => {
    const values = { spiral_mode: true, wall_loops: '1', sparse_infill_density: '0%', top_shell_layers: '0' };
    const s = settle({ values });
    expect(s.held.size).toBe(0);
    expect(s.conflicts).toEqual([]);
    expect(s.sent).toEqual(values);
  });

  it('says what the preset refuses alone, holding nothing', () => {
    const s = settle({ baseline: { spiral_mode: '1', wall_loops: '2', top_shell_layers: '0', sparse_infill_density: '0%' } });
    expect(s.held.size).toBe(0);
    expect(s.remaining).toHaveLength(1);
    expect(s.remaining[0].keys).toEqual(['spiral_mode', 'wall_loops']);
  });

  it('only says a combination while the preset’s own values are not known', () => {
    const s = settle({ values: { spiral_mode: true }, baseline: undefined, baselineKnown: false });
    expect(s.held.size).toBe(0);
    expect(s.conflicts).toHaveLength(1);
    expect(s.sent).toEqual({ spiral_mode: true });
  });

  it('holds back a ticked file value in a refused combination', () => {
    const offered: DesignOverride[] = [
      { key: 'sparse_infill_density', value: '100%', printer_coupled: false, preset_defining: false },
      { key: 'sparse_infill_pattern', value: 'gyroid', printer_coupled: false, preset_defining: false },
    ];
    const s = settle({ design: { offered, selected: new Set(['sparse_infill_density', 'sparse_infill_pattern']), slicer: 'bambu_studio' } });
    expect([...s.held].sort()).toEqual(['sparse_infill_density', 'sparse_infill_pattern']);
    expect(s.designSent).toEqual([]);
    expect(s.effective.sparse_infill_density).toBe('15%');
  });

  it('does not send a file value this slicer does not take, and says why', () => {
    const offered: DesignOverride[] = [
      { key: 'post_process', value: '/bin/sh x', printer_coupled: false, preset_defining: false },
      { key: 'no_such_option', value: '1', printer_coupled: false, preset_defining: false },
      { key: 'layer_height', value: '0', printer_coupled: false, preset_defining: true },
      { key: 'brim_type', value: 'brim_ears', printer_coupled: false, preset_defining: false },
      { key: 'wall_loops', value: '3', printer_coupled: false, preset_defining: false },
    ];
    const selected = new Set(offered.map((o) => o.key));
    const s = settle({ checks: [], design: { offered, selected, slicer: null } });
    expect(s.designRefusals).toEqual({
      post_process: { reason: 'program' },
      no_such_option: { reason: 'absent' },
      layer_height: { reason: 'range', min: 0, max: undefined, minExclusive: true },
      brim_type: { reason: 'origin' },
    });
    expect(s.designSent).toEqual(['wall_loops']);
  });

  it('sends a file value the two slicers read differently only to the one that wrote it', () => {
    const offered: DesignOverride[] = [{ key: 'brim_type', value: 'brim_ears', printer_coupled: false, preset_defining: false }];
    const selected = new Set(['brim_type']);
    expect(settle({ checks: [], design: { offered, selected, slicer: 'bambu_studio' } }).designSent).toEqual(['brim_type']);
    expect(settle({ checks: [], design: { offered, selected, slicer: 'orcaslicer' } }).designRefusals).toEqual({
      brim_type: { reason: 'meaning' },
    });
  });

  it('sends a panel value equal to the preset over a ticked file value, so the file’s does not win', () => {
    const offered: DesignOverride[] = [{ key: 'wall_loops', value: '5', printer_coupled: false, preset_defining: false }];
    const design = { offered, selected: new Set(['wall_loops']), slicer: 'bambu_studio' as const };
    const s = settle({ checks: [], values: { wall_loops: '2' }, design });
    expect(s.sent).toEqual({ wall_loops: '2' });
    expect(s.base.wall_loops).toBe('5');
    // Equal to the file's value it changes nothing, and is not sent.
    expect(settle({ checks: [], values: { wall_loops: '5' }, design }).sent).toEqual({});
  });
});

describe('the committed checks', () => {
  it('Bambu Studio: spiral vase, 100 % density with its own fix, widths at 2.5 times the nozzle', () => {
    const checks = (bsRules as { validate?: ValidateCheck[] }).validate ?? [];
    expect(checks.map((c) => c.kind).sort()).toEqual(['full_density_pattern', 'line_width', 'requires']);
    const full = checks.find((c) => c.kind === 'full_density_pattern');
    expect(full && 'fix' in full ? full.fix : undefined).toBe('zig-zag');
    const widths = checks.find((c) => c.kind === 'line_width');
    expect(widths && 'times_largest_nozzle' in widths ? widths.times_largest_nozzle : undefined).toBe(2.5);
    // Every key a check names is an option of the slicer's schema.
    const keys = checks.flatMap((c) =>
      c.kind === 'requires'
        ? [c.when, ...c.refuses.map((r) => r.key)]
        : c.kind === 'full_density_pattern'
          ? [c.density, c.pattern, c.patterns_of]
          : c.keys,
    );
    expect(keys.filter((k) => !(k in bsSchema))).toEqual([]);
  });

  it('OrcaSlicer: spiral vase, widths at 5 times the nozzle and the bridge at the smallest', () => {
    const checks = (orcaRules as { validate?: ValidateCheck[] }).validate ?? [];
    expect(checks.map((c) => c.kind).sort()).toEqual(['line_width', 'requires']);
    const widths = checks.find((c) => c.kind === 'line_width');
    expect(widths).toMatchObject({ times_largest_nozzle: 5, smallest_nozzle: ['bridge_line_width'], percent_of_largest_nozzle: true });
    const keys = checks.flatMap((c) => (c.kind === 'requires' ? [c.when, ...c.refuses.map((r) => r.key)] : c.kind === 'line_width' ? c.keys : []));
    expect(keys.filter((k) => !(k in orcaSchema))).toEqual([]);
  });

  it('holds a layer height of 0 back in both slicers', () => {
    for (const s of [bsSchema, orcaSchema] as unknown as ProcessSchema[]) {
      expect(s.layer_height.validate_min).toEqual({ value: 0, exclusive: true });
    }
  });
});
