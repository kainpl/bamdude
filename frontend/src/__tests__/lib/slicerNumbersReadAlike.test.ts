// @vitest-environment node
/**
 * A number both slicers take is either the same amount in both or a value one
 * of them reads as something else. Where the ranges differ, the slicing
 * slicer's own range refuses what it does not take (`optionRefusal`); where a
 * value inside both ranges means another thing, it is not sent to a slicer it
 * was not set under (`NAMED_ALIKE`). Every shared number whose range differs
 * or whose tooltip names a sentinel is judged here, so a new release's new
 * difference fails until somebody reads both slicers' sources and decides.
 */
import { describe, expect, it } from 'vitest';

import orcaSchemaJson from '../../data/slicer/orcaslicer/process-schema.json';
import studioSchemaJson from '../../data/slicer/bambu_studio/process-schema.json';
import { NAMED_ALIKE, PERCENT_IN_ONE, fitsOption, numericBound } from '../../lib/slicerSettings';
import type { ProcessSchema } from '../../types/slicerSettings';

const orca = orcaSchemaJson as unknown as ProcessSchema;
const studio = studioSchemaJson as unknown as ProcessSchema;

const NUMERIC = new Set(['coInt', 'coFloat', 'coPercent', 'coFloatOrPercent', 'coFloats', 'coFloatsOrPercents']);
/** A tooltip that gives a value a meaning of its own: 0, zero, -1, a negative value, auto. */
const SENTINEL = /\b0\b|\bzero\b|-1\b|negative|\bauto/i;

/**
 * `range`: the ranges differ, and every value inside both means the same.
 * `same`: one range, and the sentinel the tooltip names means the same in both.
 * `differs`: a value inside both ranges means another thing (`NAMED_ALIKE`).
 * `unit`: a bare number is a percent in one and an amount in the other (`PERCENT_IN_ONE`).
 */
const JUDGED: Record<string, 'range' | 'same' | 'differs' | 'unit'> = {
  bottom_color_penetration_layers: 'range', // OrcaSlicer's 0 (the shell layers) is below Studio's 1
  bottom_shell_thickness: 'same', // 0 switches it off in both
  bottom_surface_density: 'same',
  bridge_angle: 'range', // 0 is automatic in both; OrcaSlicer stops at 180
  bridge_flow: 'same',
  bridge_speed: 'range',
  fill_multiline: 'range',
  fuzzy_skin_point_distance: 'range',
  fuzzy_skin_thickness: 'range',
  gap_infill_speed: 'range',
  initial_layer_line_width: 'range', // 0 is the default line width in both
  initial_layer_speed: 'range',
  inner_wall_acceleration: 'same', // 0 is the normal acceleration in both (GCode.cpp asks `> 0`)
  inner_wall_line_width: 'range',
  inner_wall_speed: 'range',
  internal_solid_infill_line_width: 'range',
  internal_solid_infill_speed: 'range',
  ironing_inset: 'differs', // 0: Studio keeps no inset, OrcaSlicer half the nozzle
  ironing_speed: 'range',
  line_width: 'range',
  max_bridge_length: 'same',
  max_travel_detour_distance: 'same',
  mmu_segmented_region_interlocking_depth: 'same',
  mmu_segmented_region_max_width: 'same', // 0 switches it off in both
  outer_wall_line_width: 'range',
  outer_wall_speed: 'range',
  prime_tower_brim_width: 'same', // a negative width is automatic in both
  print_flow_ratio: 'same', // the object's flow multiplier in both
  raft_contact_distance: 'same',
  raft_first_layer_expansion: 'range', // Studio's -1 (automatic) is below OrcaSlicer's 0
  seam_slope_min_length: 'same',
  seam_slope_start_height: 'same',
  skirt_distance: 'range',
  skirt_loops: 'same',
  small_perimeter_speed: 'range', // Studio's 0 (automatic) is below OrcaSlicer's 1
  sparse_infill_line_width: 'range',
  sparse_infill_speed: 'range',
  standby_temperature_delta: 'range',
  support_bottom_interface_spacing: 'same', // 0 is a solid interface in both
  support_bottom_z_distance: 'range',
  support_interface_spacing: 'same', // 0 is a solid interface in both
  support_line_width: 'range',
  support_speed: 'range',
  support_threshold_angle: 'range', // OrcaSlicer's 0 (the overlap threshold) is below Studio's 1
  support_top_z_distance: 'range',
  top_color_penetration_layers: 'range',
  top_shell_thickness: 'same',
  top_surface_density: 'same', // 0 % is walls only in both
  top_surface_line_width: 'range',
  top_surface_speed: 'range',
  tree_support_branch_diameter_angle: 'same',
  tree_support_tip_diameter: 'range',
  tree_support_wall_count: 'differs', // 0: Studio allows infill-only support, OrcaSlicer counts walls itself
  wipe_speed: 'unit', // Studio: a percent of the travel speed; OrcaSlicer: mm/s unless written with %
  xy_contour_compensation: 'same',
  xy_hole_compensation: 'same',
};

const bounds = (schema: ProcessSchema, key: string) => [numericBound(schema[key].min), numericBound(schema[key].max)];

describe('numbers the slicers share', () => {
  it('are each read and judged where their ranges differ or a tooltip names a sentinel', () => {
    const found = Object.keys(studio)
      .filter((key) => orca[key] && NUMERIC.has(studio[key].type) && NUMERIC.has(orca[key].type))
      .filter(
        (key) =>
          JSON.stringify(bounds(studio, key)) !== JSON.stringify(bounds(orca, key)) ||
          SENTINEL.test(studio[key].tooltip ?? '') ||
          SENTINEL.test(orca[key].tooltip ?? ''),
      )
      .sort();
    expect(found).toEqual(Object.keys(JUDGED).sort());
  });

  it('differ in range where judged so, and only there', () => {
    for (const [key, verdict] of Object.entries(JUDGED)) {
      const differ = JSON.stringify(bounds(studio, key)) !== JSON.stringify(bounds(orca, key));
      if (verdict === 'range') expect(differ, key).toBe(true);
      if (verdict === 'same') expect(differ, key).toBe(false);
    }
  });

  it('read as a percent in one and an amount in the other are kept from the other slicer', () => {
    const unit = Object.keys(JUDGED).filter((key) => JUDGED[key] === 'unit');
    expect(unit.filter((key) => !PERCENT_IN_ONE.includes(key))).toEqual([]);
  });

  it('that mean another thing are the numbers kept from the other slicer, each inside both ranges', () => {
    const numbersAlike = Object.keys(NAMED_ALIKE).filter((key) => !studio[key]?.enum_values).sort();
    expect(numbersAlike).toEqual(Object.keys(JUDGED).filter((key) => JUDGED[key] === 'differs').sort());
    for (const key of numbersAlike) {
      for (const value of NAMED_ALIKE[key]) {
        expect(fitsOption(studio[key], value), `${key} ${value} in Studio`).toBe(true);
        expect(fitsOption(orca[key], value), `${key} ${value} in OrcaSlicer`).toBe(true);
      }
    }
  });
});
