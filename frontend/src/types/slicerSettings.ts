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
}

export type ProcessSchema = Record<string, ProcessOption>;

/**
 * A check of the slicer's `validate` that reads more than one option, which
 * its command line refuses the whole slice for (`validate` in the rules file).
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
    };

export interface ProcessGroup {
  group: string;
  options: string[];
}

export interface ProcessPage {
  page: string;
  icon?: string;
  groups: ProcessGroup[];
}

export type ProcessUiTree = ProcessPage[];
