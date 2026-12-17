/**
 * The slicers' Filament tab as the slice dialog reads it (G01·Н §12, upstream #3878): the
 * extracted per-filament options read as the one value of the slot, the printer's facts the tab's
 * rules ask, and the variant(s) of a dual-nozzle profile a value set here goes into – the variants
 * the slice writes, by the sides the plan may put the filament on and the flow of each side.
 */
import { describe, expect, it } from 'vitest';

import { factValues, loadSlicerFilamentData } from '../../lib/slicerFilamentData';
import { filamentVariantView, variantPositions } from '../../components/slice-filament/variants';

/** H2D PLA: a value per variant of the profile, as Bambu Studio's profile holds them. */
const H2D_PLA = {
  filament_extruder_variant: ['Direct Drive Standard', 'Direct Drive High Flow', 'Direct Drive E3D High Flow'],
  filament_max_volumetric_speed: ['25', '40', '40'],
  filament_retraction_length: ['0.4', '0.4', '1'],
  nozzle_temperature: ['220', '220', '220'],
  fan_max_speed: ['80'],
  filament_type: ['PLA'],
};
/** The H2D's two sides as the printer profile names them (`extruder_variant_list`). */
const H2D = {
  extruderTypes: ['Direct Drive', 'Direct Drive'],
  classes: [
    ['Standard', 'High Flow', 'E3D High Flow'],
    ['Standard', 'High Flow', 'TPU High Flow', 'E3D High Flow'],
  ],
};

describe('the variant a value goes into', () => {
  it('is the fixed side’s, at its flow', () => {
    expect(variantPositions(H2D_PLA.filament_extruder_variant, H2D, [1], { 1: 'Standard', 2: 'High Flow' })).toEqual([0]);
    expect(variantPositions(H2D_PLA.filament_extruder_variant, H2D, [2], { 1: 'Standard', 2: 'High Flow' })).toEqual([1]);
  });

  it('is every variant the sides may print with when no side is fixed', () => {
    // Each side's flow named: the variants of both.
    expect(variantPositions(H2D_PLA.filament_extruder_variant, H2D, null, { 1: 'Standard', 2: 'High Flow' })).toEqual([0, 1]);
    // No flow named: every variant either side has.
    expect(variantPositions(H2D_PLA.filament_extruder_variant, H2D, null, {})).toEqual([0, 1, 2]);
    // A side without a flow named takes every flow it has.
    expect(variantPositions(H2D_PLA.filament_extruder_variant, H2D, [1], {})).toEqual([0, 1, 2]);
  });

  it('is the single value of a profile without variants, and every one of an unread printer', () => {
    expect(variantPositions(['Direct Drive Standard'], H2D, [1], {})).toBeNull();
    expect(variantPositions([], H2D, null, {})).toBeNull();
    expect(variantPositions(H2D_PLA.filament_extruder_variant, null, [1], { 1: 'Standard' })).toEqual([0, 1, 2]);
    // Nothing matches (another printer's names): every variant, so a typed value is never lost.
    expect(variantPositions(H2D_PLA.filament_extruder_variant, { extruderTypes: ['Bowden'], classes: [['Standard']] }, null, {})).toEqual([0, 1, 2]);
  });

  it('shows one value where the variants agree and each one where they differ', () => {
    const one = filamentVariantView(H2D_PLA, H2D, [1], { 1: 'Standard', 2: 'High Flow' });
    expect(one.positions).toEqual([0]);
    expect(one.baseline.filament_max_volumetric_speed).toBe('25');
    expect(one.differing).toEqual({});

    const both = filamentVariantView(H2D_PLA, H2D, null, { 1: 'Standard', 2: 'High Flow' });
    expect(both.baseline.filament_max_volumetric_speed).toBe('25');
    expect(both.differing.filament_max_volumetric_speed).toEqual([
      { name: 'Direct Drive Standard', value: '25' },
      { name: 'Direct Drive High Flow', value: '40' },
    ]);
    // Agreeing variants and a key of one entry read as one value.
    expect(both.differing.filament_retraction_length).toBeUndefined();
    expect(both.baseline.nozzle_temperature).toBe('220');
    expect(both.baseline.fan_max_speed).toBe('80');
    expect(both.variants).toEqual(['Direct Drive Standard', 'Direct Drive High Flow']);
  });
});

describe('the printer facts the tab’s rules read', () => {
  it('takes a value, a list’s length and its largest entry; a project fact is not the printer’s', () => {
    const facts = {
      'printer.support_air_filtration': { source: 'printer', key: 'support_air_filtration' },
      'printer.nozzle_diameter.size': { source: 'printer', key: 'nozzle_diameter', size: true },
      'printer.extruder_max_nozzle_count.max': { source: 'printer', key: 'extruder_max_nozzle_count', max: true },
      'project.prime_volume_mode': { source: 'project', key: 'prime_volume_mode' },
    } as const;
    const values = factValues(facts, {
      support_air_filtration: '1',
      nozzle_diameter: ['0.4', '0.4'],
      extruder_max_nozzle_count: '1,6',
    });
    expect(values).toEqual({
      'printer.support_air_filtration': '1',
      'printer.nozzle_diameter.size': 2,
      'printer.extruder_max_nozzle_count.max': 6,
    });
    expect(factValues(facts, undefined)).toEqual({});
  });
});

describe('the Filament tab’s data', () => {
  it('reads a per-filament option as the slot’s one value, keeping what the tab says of it', async () => {
    const studio = await loadSlicerFilamentData('bambu_studio');
    const speed = studio.schema.filament_max_volumetric_speed;
    expect(speed.type).toBe('coFloat');
    expect(speed.default).toBe(2);
    expect(studio.schema.nozzle_temperature.type).toBe('coInt');
    expect(studio.schema.filament_retraction_length.nullable).toBe(true);
    expect(studio.schema.filament_type.read_only).toBe(true);
    // A line names its options with its own words: Studio's «Linear ramp up to – At … layers».
    expect(studio.schema.full_fan_speed_layer.label).toBe('At');
    expect(studio.schema.full_fan_speed_layer.sidetext).toBe('layers');
    const basic = studio.tree[0].groups.find((g) => g.group === 'Basic information');
    expect(basic?.lines?.find((l) => l.label === 'Recommended nozzle temperature')?.options).toEqual([
      'nozzle_temperature_range_low',
      'nozzle_temperature_range_high',
    ]);
    expect(Object.keys(studio.facts)).toContain('printer.support_air_filtration');

    const orca = await loadSlicerFilamentData('orcaslicer');
    expect(orca.schema.filament_z_hop_types.type).toBe('coEnum');
    expect(orca.schema.filament_z_hop_types.default).toBe('Slope Lift');
  });
});
