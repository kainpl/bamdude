/**
 * Types for a slicer's process-settings data.
 *
 * The JSON under `src/data/slicer/<slicer>/` is extracted from that slicer's
 * own sources (`PrintConfig.cpp`, `Preset.cpp`, `Tab.cpp`,
 * `ConfigManipulation.cpp`) by `scripts/extract_slicer_process_schema.py`.
 * These types describe that shape.
 */

/** A value the user has set for one process option, in its slicer-side form. */
export type SettingValue = string | number | boolean | Array<string | number | boolean>;

/**
 * The slicer's `ConfigOptionType` names, as they appear in the extracted schema.
 * The plural forms are per-extruder vectors.
 */
export type OptionType =
  | 'coBool'
  | 'coBools'
  | 'coInt'
  | 'coFloat'
  | 'coFloats'
  | 'coPercent'
  | 'coFloatOrPercent'
  | 'coFloatsOrPercents'
  | 'coEnum'
  | 'coString';

/**
 * The slicer's setting visibility tiers, mirrored by the panel's mode switch.
 * The extractor leaves `develop` – the slicer's developer mode – out of the
 * process tab.
 */
export type OptionMode = 'simple' | 'advanced' | 'expert' | 'develop';

export interface ProcessOption {
  type: OptionType;
  mode: OptionMode;
  label: string;
  tooltip?: string;
  /** Unit shown after the input ("mm", "mm/s²", "%"). */
  sidetext?: string;
  /**
   * Bounds, normalised out of their C++ source form by the extractor (a named
   * constant read as its number). Typed as string too for a bound it could not
   * read; coerce with ``numericBound`` rather than assuming a number.
   */
  min?: number | string;
  max?: number | string;
  /**
   * A lower bound the slicer's `validate` holds the option to besides its
   * range, which its command line refuses the whole slice for: above `value`
   * when `exclusive` (a layer height of 0), else at least `value`.
   */
  validate_min?: { value: number; exclusive: boolean };
  enum_values?: string[];
  enum_labels?: string[];
  default?: SettingValue;
  /**
   * A Filament tab's Setting Overrides option (G01·Н §12): `nil` is «not overridden», the
   * printer's own value holds.
   */
  nullable?: boolean;
  /** Shown by the tab and never changed there: the filament's identity (`filament_type`). */
  read_only?: boolean;
}

export type ProcessSchema = Record<string, ProcessOption>;

/** A test of one option: on, off, above a number, or one of some choices. */
export interface ValueTest {
  key: string;
  op: 'true' | 'false' | '>' | 'in';
  value?: number;
  values?: string[];
}

/** A condition: every group holds, each when one of its tests does. */
export type ValueCondition = ValueTest[][];

/**
 * A check that reads more than one option, which the slicer's command line
 * refuses the whole slice for (`validate` in the rules file): read from its
 * `validate` (the whole configuration) and `Print::validate` (each object).
 *
 * `requires`: while `when` is on, each of `refuses` holding refuses the slice
 * (the spiral vase: one wall, no sparse infill, no top layers, no supports).
 * `op: 'true'` is the option switched on.
 *
 * `full_density_pattern`: at `at` % `density` takes only a `pattern` that
 * `patterns_of` offers too; `fix` is the one the slicer's own tab switches to.
 *
 * `line_width`: each of `keys` at most `times_largest_nozzle` times the
 * printer's largest nozzle, those in `smallest_nozzle` at most its smallest;
 * a percent is of the largest nozzle where `percent_of_largest_nozzle`.
 *
 * Each object's (`Print::validate`), where a nozzle is the printer preset's
 * own (`primary`, Bambu Studio's `printer_variant`) or one the print uses
 * (`used`, which depends on the model's filaments):
 *
 * `layer_nozzle`: each of `keys` no higher than the nozzle.
 *
 * `object_line_width`: each of `keys` (those in `when` only while their
 * condition holds) wider than `layer`, 0 being the automatic width, and at
 * most `times_nozzle` times the nozzle; a percent is of a nozzle the print
 * uses where `percent_of_used_nozzle`.
 *
 * `bridge_layer`: while `when` holds (the thick bridges not both on), `key`
 * no narrower than `layer`; a percent is of its filament's nozzle.
 *
 * `organic_tree`: while `when` holds (supports with an organic tree), `tip` no
 * narrower than the support line, `branch` no narrower than `branch_times` the
 * line nor than `tip`; the line is `width[0]` when above 0, else `width[1]`,
 * and at 0 the nozzle.
 */
export type ValidateCheck =
  | {
      kind: 'requires';
      when: string;
      refuses: Array<{ key: string; op: '!=' | '>' | '>=' | '<' | '<=' | '==' | 'true'; value?: number }>;
    }
  | { kind: 'full_density_pattern'; density: string; at: number; patterns_of: string; pattern: string; fix?: string }
  | {
      kind: 'line_width';
      keys: string[];
      times_largest_nozzle: number;
      smallest_nozzle?: string[];
      percent_of_largest_nozzle: boolean;
    }
  | { kind: 'layer_nozzle'; keys: string[]; nozzle: 'primary' | 'used' }
  | {
      kind: 'object_line_width';
      keys: string[];
      layer: string;
      percent_of_used_nozzle: boolean;
      times_nozzle: number;
      nozzle: 'primary' | 'used';
      when?: Record<string, ValueCondition>;
    }
  | { kind: 'bridge_layer'; key: string; layer: string; when: ValueCondition }
  | { kind: 'organic_tree'; when: ValueCondition; tip: string; branch: string; width: string[]; branch_times: number };

export interface ProcessGroup {
  group: string;
  options: string[];
  /**
   * The group's lines of several options or with a label of their own (the Filament tab's
   * «Nozzle: Initial layer, Other layers»): each named once, above its options.
   */
  lines?: ProcessLine[];
}

export interface ProcessLine {
  label: string;
  tooltip?: string;
  options: string[];
}

export interface ProcessPage {
  page: string;
  icon?: string;
  groups: ProcessGroup[];
}

export type ProcessUiTree = ProcessPage[];
