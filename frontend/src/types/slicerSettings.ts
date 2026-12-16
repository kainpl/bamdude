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
  enum_values?: string[];
  enum_labels?: string[];
  default?: SettingValue;
}

export type ProcessSchema = Record<string, ProcessOption>;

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
