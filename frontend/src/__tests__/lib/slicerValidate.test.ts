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

import { OWN_LABEL_KEYS } from '../../lib/slicerSettingsText';
import { checkKeys, conflictFix, settleSlice, validateConflicts } from '../../lib/slicerValidate';
import type { Conflict, SliceInputs } from '../../lib/slicerValidate';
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

  it('only says a combination that rests on the preset while its own values are not known', () => {
    const s = settle({ values: { spiral_mode: true }, baseline: undefined, baselineKnown: false });
    expect(s.held.size).toBe(0);
    expect(s.conflicts).toHaveLength(1);
    expect(s.sent).toEqual({ spiral_mode: true });
  });

  it('holds back a combination the panel’s values make alone, the preset unknown', () => {
    const s = settle({ values: { spiral_mode: true, wall_loops: '3' }, baseline: undefined, baselineKnown: false });
    expect([...s.held].sort()).toEqual(['spiral_mode', 'wall_loops']);
    expect(s.sent).toEqual({});
  });

  it('holds back a width wider than the read nozzles allow, the preset unknown', () => {
    const s = settle({
      checks: [WIDTHS_BS],
      values: { line_width: '1.2' },
      baseline: undefined,
      baselineKnown: false,
      nozzles: [0.4],
    });
    expect([...s.held]).toEqual(['line_width']);
    expect(s.sent).toEqual({});
  });

  it('only says a density whose pattern is the unknown preset’s', () => {
    const s = settle({ values: { sparse_infill_density: '100%' }, baseline: undefined, baselineKnown: false });
    expect(s.conflicts).toHaveLength(1);
    expect(s.held.size).toBe(0);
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

describe('each object’s checks (Print::validate), on the committed data', () => {
  const BS = bsSchema as unknown as ProcessSchema;
  const ORCA = orcaSchema as unknown as ProcessSchema;
  const bsChecks = (bsRules as { validate?: ValidateCheck[] }).validate ?? [];
  const orcaChecks = (orcaRules as { validate?: ValidateCheck[] }).validate ?? [];
  const of = <K extends Conflict['kind']>(kind: K, conflicts: Conflict[]) =>
    conflicts.filter((c): c is Extract<Conflict, { kind: K }> => c.kind === kind);

  it('holds a layer to Bambu Studio’s own nozzle, OrcaSlicer’s to the largest a print may use', () => {
    // Bambu Studio: the preset's nozzle, whatever else the printer holds.
    expect(of('layer_nozzle', validateConflicts({ layer_height: '0.3' }, BS, bsChecks, [0.2, 0.4], 0.2))).toEqual([
      { kind: 'layer_nozzle', keys: ['layer_height'], nozzle: 0.2 },
    ]);
    // With no variant named, the first nozzle.
    expect(of('layer_nozzle', validateConflicts({ layer_height: '0.3' }, BS, bsChecks, [0.2, 0.4]))).toHaveLength(1);
    expect(of('layer_nozzle', validateConflicts({ layer_height: '0.4' }, BS, bsChecks, [0.4]))).toEqual([]);
    // OrcaSlicer: which nozzles a print uses depends on its filaments; above the largest is refused whichever.
    expect(of('layer_nozzle', validateConflicts({ layer_height: '0.6' }, ORCA, orcaChecks, [0.4, 0.8]))).toEqual([]);
    expect(of('layer_nozzle', validateConflicts({ initial_layer_print_height: '0.9' }, ORCA, orcaChecks, [0.4, 0.8]))).toEqual(
      [{ kind: 'layer_nozzle', keys: ['initial_layer_print_height'], nozzle: 0.8 }],
    );
    // No nozzle read, no layer judged.
    expect(of('layer_nozzle', validateConflicts({ layer_height: '3' }, BS, bsChecks))).toEqual([]);
  });

  it('refuses a line no wider than the layer, but the automatic 0, and the support’s only with support', () => {
    // Bambu Studio's defaults: 0.4 mm widths, the outer wall's 0.
    const [plain] = of('line_width_layer', validateConflicts({ layer_height: '0.4' }, BS, bsChecks, [0.4]));
    expect(plain.layer).toBe(0.4);
    expect(plain.keys[0]).toBe('layer_height');
    expect(plain.widths).toContain('line_width');
    expect(plain.widths).not.toContain('outer_wall_line_width');
    expect(plain.widths).not.toContain('support_line_width');
    const [supported] = of(
      'line_width_layer',
      validateConflicts({ layer_height: '0.4', enable_support: true }, BS, bsChecks, [0.4]),
    );
    expect(supported.widths).toContain('support_line_width');
    expect(supported.keys).toContain('enable_support');
    // Wider than the layer is taken.
    expect(of('line_width_layer', validateConflicts({ layer_height: '0.3' }, BS, bsChecks, [0.4]))).toEqual([]);
  });

  it('reads OrcaSlicer’s percent widths of the largest nozzle a print may use, its locked zag lines only with it', () => {
    const [one] = of('line_width_layer', validateConflicts({ layer_height: '0.4', line_width: '100%' }, ORCA, orcaChecks, [0.4]));
    expect(one.widths).toEqual(['line_width']);
    // A larger nozzle the print may use makes the line wider than the layer: not refused for certain.
    expect(
      of('line_width_layer', validateConflicts({ layer_height: '0.4', line_width: '100%' }, ORCA, orcaChecks, [0.4, 0.8])),
    ).toEqual([]);
    const [zag] = of(
      'line_width_layer',
      validateConflicts({ layer_height: '0.4', sparse_infill_pattern: 'lockedzag' }, ORCA, orcaChecks, [0.4]),
    );
    expect(zag.widths).toEqual(['skin_infill_line_width', 'skeleton_infill_line_width']);
    expect(zag.keys).toContain('sparse_infill_pattern');
  });

  it('holds Bambu Studio’s widths to 2.5 times its own nozzle, said once with the tighter bound', () => {
    expect(of('line_width', validateConflicts({ line_width: '1.1' }, BS, bsChecks, [0.4]))).toEqual([
      { kind: 'line_width', keys: ['line_width'], max: 1, nozzle: 0.4, smallest: false },
    ]);
    expect(of('line_width', validateConflicts({ line_width: '0.6' }, BS, bsChecks, [0.4, 0.4], 0.2))).toEqual([
      { kind: 'line_width', keys: ['line_width'], max: 0.5, nozzle: 0.2, smallest: false },
    ]);
    // Over `validate`'s 2.5 × the largest (1.5 mm) and the object's 2.5 × the preset's own (1 mm): said once, at 1.
    expect(
      of('line_width', validateConflicts({ inner_wall_line_width: '1.6' }, BS, bsChecks, [0.4, 0.6], 0.4)),
    ).toEqual([{ kind: 'line_width', keys: ['inner_wall_line_width'], max: 1, nozzle: 0.4, smallest: false }]);
  });

  it('refuses OrcaSlicer’s bridge narrower than the layer unless thick bridges are both on', () => {
    expect(
      of('bridge_layer', validateConflicts({ bridge_line_width: '50%', layer_height: '0.28' }, ORCA, orcaChecks, [0.4])),
    ).toEqual([
      {
        kind: 'bridge_layer',
        keys: ['bridge_line_width', 'layer_height', 'thick_bridges'],
        layer: 0.28,
        thick: ['thick_bridges', 'thick_internal_bridges'],
      },
    ]);
    const thick = { thick_bridges: true, thick_internal_bridges: true };
    expect(
      of('bridge_layer', validateConflicts({ ...thick, bridge_line_width: '50%', layer_height: '0.28' }, ORCA, orcaChecks, [0.4])),
    ).toEqual([]);
    // As wide as the layer is a round strand, taken.
    expect(of('bridge_layer', validateConflicts({ bridge_line_width: '0.28', layer_height: '0.28' }, ORCA, orcaChecks))).toEqual([]);
    // 0 is no width the slicer checks.
    expect(of('bridge_layer', validateConflicts({ bridge_line_width: '0', layer_height: '0.28' }, ORCA, orcaChecks))).toEqual([]);
  });

  it('holds OrcaSlicer’s organic tree tip and branch to the support line, only with organic tree supports', () => {
    const tree = { enable_support: true, support_type: 'tree(auto)', support_style: 'organic' };
    const switches = ['enable_support', 'support_type', 'support_style'];
    // No support line set: the default line's 0 is the nozzle.
    const sized = { ...tree, tree_support_tip_diameter: '0.3', tree_support_branch_diameter_organic: '0.25' };
    expect(of('organic_tree', validateConflicts(sized, ORCA, orcaChecks, [0.4]))).toEqual([
      { kind: 'organic_tree', check: 'tip', keys: ['tree_support_tip_diameter', 'line_width', 'support_line_width', ...switches], min: 0.4 },
      {
        kind: 'organic_tree',
        check: 'branch',
        keys: ['tree_support_branch_diameter_organic', 'line_width', 'support_line_width', ...switches],
        min: 0.8,
        times: 2,
      },
      {
        kind: 'organic_tree',
        check: 'branch_tip',
        keys: ['tree_support_branch_diameter_organic', 'tree_support_tip_diameter', ...switches],
        min: 0.3,
      },
    ]);
    // A branch as wide as the tip and the line, narrower than two lines.
    expect(
      of(
        'organic_tree',
        validateConflicts(
          { ...tree, tree_support_tip_diameter: '0.4', tree_support_branch_diameter_organic: '0.6' },
          ORCA,
          orcaChecks,
          [0.4],
        ),
      ).map((c) => c.check),
    ).toEqual(['branch']);
    // The support line, set, is the one compared.
    const [tip] = of(
      'organic_tree',
      validateConflicts({ ...tree, support_line_width: '0.5', tree_support_tip_diameter: '0.45' }, ORCA, orcaChecks, [0.4]),
    );
    expect(tip).toMatchObject({ check: 'tip', keys: ['tree_support_tip_diameter', 'support_line_width', ...switches] });
    // Supports off, or not an organic tree: nothing.
    expect(of('organic_tree', validateConflicts({ ...sized, enable_support: false }, ORCA, orcaChecks, [0.4]))).toEqual([]);
    expect(of('organic_tree', validateConflicts({ ...sized, support_style: 'tree_slim' }, ORCA, orcaChecks, [0.4]))).toEqual([]);
    // The branch below the tip needs no nozzle.
    expect(of('organic_tree', validateConflicts(sized, ORCA, orcaChecks)).map((c) => c.check)).toEqual(['branch_tip']);
  });

  it('holds a percent of the nozzle each check to the nozzle that refuses least', () => {
    // OrcaSlicer's bridge: 50 % of the largest nozzle a print may use (0.8) is 0.4, as wide as a 0.4 layer.
    expect(
      of('bridge_layer', validateConflicts({ bridge_line_width: '50%', layer_height: '0.4' }, ORCA, orcaChecks, [0.4, 0.8])),
    ).toEqual([]);
    expect(
      of('bridge_layer', validateConflicts({ bridge_line_width: '50%', layer_height: '0.42' }, ORCA, orcaChecks, [0.4, 0.8])),
    ).toHaveLength(1);
    // The organic support line: 100 % of the smallest nozzle (0.4); a 0.5 tip is wider, whichever the print uses.
    const tree = { enable_support: true, support_type: 'tree(auto)', support_style: 'organic' };
    const line = { ...tree, support_line_width: '100%', tree_support_branch_diameter_organic: '2' };
    expect(
      of('organic_tree', validateConflicts({ ...line, tree_support_tip_diameter: '0.5' }, ORCA, orcaChecks, [0.4, 0.8])),
    ).toEqual([]);
    expect(
      of('organic_tree', validateConflicts({ ...line, tree_support_tip_diameter: '0.35' }, ORCA, orcaChecks, [0.4, 0.8])),
    ).toMatchObject([{ check: 'tip', min: 0.4 }]);
    // Its 0 is the nozzle itself: the smallest again.
    expect(
      of(
        'organic_tree',
        validateConflicts({ ...tree, line_width: '0', tree_support_tip_diameter: '0.5' }, ORCA, orcaChecks, [0.4, 0.8]),
      ),
    ).toEqual([]);
  });

  it('holds back a support line of 0 set here, whose fallback makes the organic tip refused', () => {
    const baseline = {
      enable_support: '1',
      support_type: 'tree(auto)',
      support_style: 'organic',
      support_line_width: '0.3',
      line_width: '0.5',
      tree_support_tip_diameter: '0.4',
      tree_support_branch_diameter_organic: '2',
    };
    const s = settleSlice({
      schema: ORCA,
      checks: orcaChecks,
      values: { support_line_width: '0' },
      baseline,
      baselineKnown: true,
      origin: { slicer: 'orcaslicer' },
      design: { offered: [], selected: new Set(), slicer: null },
      nozzles: [0.4],
    });
    expect([...s.held]).toEqual(['support_line_width']);
    expect(s.sent).toEqual({});
    expect(s.remaining).toEqual([]);
  });

  it('while the preset is unknown, only says an organic tip held to a fallback line the preset may not choose', () => {
    // The support line is the preset's: one of its own (as OrcaSlicer's Bambu Lab presets set, 0.42) takes the tip.
    const values = {
      enable_support: true,
      support_type: 'tree(auto)',
      support_style: 'organic',
      tree_support_tip_diameter: '0.5',
      line_width: '0.6',
    };
    const s = settleSlice({
      schema: ORCA,
      checks: orcaChecks,
      values,
      baseline: undefined,
      baselineKnown: false,
      origin: { slicer: 'orcaslicer' },
      design: { offered: [], selected: new Set(), slicer: null },
      nozzles: [0.4],
    });
    expect(of('organic_tree', s.conflicts).map((c) => c.check)).toEqual(['tip']);
    expect([...s.held]).toEqual([]);
    expect(Object.keys(s.sent).sort()).toEqual(Object.keys(values).sort());
    // A support line set here is the slice's own: the tip under it is held.
    const own = settleSlice({
      schema: ORCA,
      checks: orcaChecks,
      values: { ...values, support_line_width: '0.55' },
      baseline: undefined,
      baselineKnown: false,
      origin: { slicer: 'orcaslicer' },
      design: { offered: [], selected: new Set(), slicer: null },
      nozzles: [0.4],
    });
    expect(own.held.has('support_line_width')).toBe(true);
    expect(own.held.has('tree_support_tip_diameter')).toBe(true);
  });

  it('holds back a layer set above the nozzle, and the slice runs with the preset’s', () => {
    const s = settleSlice({
      schema: BS,
      checks: bsChecks,
      values: { layer_height: '0.6' },
      baseline: { layer_height: '0.2' },
      baselineKnown: true,
      origin: { slicer: 'bambu_studio' },
      design: { offered: [], selected: new Set(), slicer: null },
      nozzles: [0.4],
    });
    expect([...s.held]).toEqual(['layer_height']);
    expect(s.sent).toEqual({});
    expect(s.effective.layer_height).toBe('0.2');
    expect(s.remaining).toEqual([]);
  });

  it('holds a layer to the printer preset’s own nozzle, not to the first it lists', () => {
    const settle = (primaryNozzle?: number) =>
      settleSlice({
        schema: BS,
        checks: bsChecks,
        values: { layer_height: '0.3' },
        baseline: { layer_height: '0.2' },
        baselineKnown: true,
        origin: { slicer: 'bambu_studio' },
        design: { offered: [], selected: new Set(), slicer: null },
        nozzles: [0.4],
        primaryNozzle,
      });
    expect([...settle(0.2).held]).toEqual(['layer_height']);
    expect([...settle().held]).toEqual([]);
  });
});

describe('the committed checks', () => {
  it('Bambu Studio: spiral vase, 100 % density with its own fix, widths at 2.5 times the nozzle', () => {
    const checks = (bsRules as { validate?: ValidateCheck[] }).validate ?? [];
    expect(checks.map((c) => c.kind).sort()).toEqual([
      'full_density_pattern',
      'layer_nozzle',
      'line_width',
      'object_line_width',
      'requires',
    ]);
    const full = checks.find((c) => c.kind === 'full_density_pattern');
    expect(full && 'fix' in full ? full.fix : undefined).toBe('zig-zag');
    const widths = checks.find((c) => c.kind === 'line_width');
    expect(widths && 'times_largest_nozzle' in widths ? widths.times_largest_nozzle : undefined).toBe(2.5);
    // Each object's: the layers and widths against the preset's own nozzle.
    expect(checks.find((c) => c.kind === 'layer_nozzle')).toEqual({
      kind: 'layer_nozzle',
      keys: ['initial_layer_print_height', 'layer_height'],
      nozzle: 'primary',
    });
    expect(checks.find((c) => c.kind === 'object_line_width')).toMatchObject({
      times_nozzle: 2.5,
      nozzle: 'primary',
      percent_of_used_nozzle: false,
      when: { support_line_width: expect.any(Array) },
    });
    // Every key a check names is an option of the slicer's schema.
    expect(checks.flatMap(checkKeys).filter((k) => !(k in bsSchema))).toEqual([]);
  });

  it('OrcaSlicer: spiral vase, widths at 5 times the nozzle and the bridge at the smallest', () => {
    const checks = (orcaRules as { validate?: ValidateCheck[] }).validate ?? [];
    expect(checks.map((c) => c.kind).sort()).toEqual([
      'bridge_layer',
      'layer_nozzle',
      'line_width',
      'object_line_width',
      'organic_tree',
      'requires',
    ]);
    const widths = checks.find((c) => c.kind === 'line_width');
    expect(widths).toMatchObject({ times_largest_nozzle: 5, smallest_nozzle: ['bridge_line_width'], percent_of_largest_nozzle: true });
    expect(checks.find((c) => c.kind === 'layer_nozzle')).toMatchObject({ nozzle: 'used' });
    expect(checks.find((c) => c.kind === 'organic_tree')).toMatchObject({
      tip: 'tree_support_tip_diameter',
      branch: 'tree_support_branch_diameter_organic',
      width: ['support_line_width', 'line_width'],
      branch_times: 2,
    });
    expect(checks.flatMap(checkKeys).filter((k) => !(k in orcaSchema))).toEqual([]);
  });

  it('names every option a check names in words: the slicer’s label, else ours', () => {
    for (const [rules, s] of [
      [bsRules, bsSchema],
      [orcaRules, orcaSchema],
    ] as unknown as Array<[{ validate?: ValidateCheck[] }, ProcessSchema]>) {
      const keys = (rules.validate ?? []).flatMap(checkKeys);
      expect(keys.filter((k) => !s[k]?.label && !OWN_LABEL_KEYS.includes(k))).toEqual([]);
    }
  });

  it('holds a layer height of 0 back in both slicers', () => {
    for (const s of [bsSchema, orcaSchema] as unknown as ProcessSchema[]) {
      expect(s.layer_height.validate_min).toEqual({ value: 0, exclusive: true });
    }
  });
});
