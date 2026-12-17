/**
 * The Filament tab of each slicer BamDude slices with (G01·Н §12, upstream #3878): its options,
 * its own tab, the rules it greys out or hides options by and the Ukrainian text of them,
 * extracted from that slicer's sources at the release the sidecar runs
 * (`scripts/extract_slicer_filament_schema.py`, `src/data/slicer/<slicer>/filament-*`).
 *
 * A filament option is a list – one entry per filament of a project, per variant of a
 * dual-nozzle profile. The slice dialog edits one slot's profile, whose value for this slice is
 * one value (the variant the slice writes), so every option is read here as its single form:
 * `coFloats` as `coFloat`, its default as its first entry. What a line of the tab names its
 * options by (Studio's «Linear ramp up to – At … layers») is the option's label and unit here.
 *
 * Each file is a chunk of its own, loaded once per slicer when the tab is opened.
 */
import { useEffect, useState } from 'react';

import type { SlicerKind } from '../hooks/useSlicerHealth';
import type { OptionType, ProcessLine, ProcessOption, ProcessSchema, ProcessUiTree, SettingValue } from '../types/slicerSettings';
import type { SlicerProcessData } from './slicerProcessData';
import type { ToggleRules } from './slicerToggle';

/** A value the tab's rules read that is no filament option: the printer profile's or the project's. */
export interface FactSpec {
  source: 'printer' | 'project';
  key: string;
  /** The length of the list (`nozzle_diameter.size`). */
  size?: boolean;
  /** The largest entry (`extruder_max_nozzle_count.max`). */
  max?: boolean;
}

export interface SlicerFilamentData extends SlicerProcessData {
  /** The facts the rules read, by the name they read them under (`printer.<key>`). */
  facts: Record<string, FactSpec>;
}

type RawOption = Omit<ProcessOption, 'type'> & { type: string };
type RawLine = ProcessLine & { labels?: Record<string, string>; sidetexts?: Record<string, string> };
type RawTree = Array<{ page: string; icon?: string; groups: Array<{ group: string; options: string[]; lines?: RawLine[] }> }>;
type RawRules = ToggleRules & { facts?: Record<string, FactSpec> };

/** Each per-filament type read as one value. */
const SINGLE: Record<string, OptionType> = {
  coFloats: 'coFloat',
  coInts: 'coInt',
  coBools: 'coBool',
  coPercents: 'coPercent',
  coFloatsOrPercents: 'coFloatOrPercent',
  coStrings: 'coString',
  coEnums: 'coEnum',
};

/** One option as the slot's one value. */
function single(option: RawOption): ProcessOption {
  const type = (SINGLE[option.type] ?? option.type) as OptionType;
  const value = Array.isArray(option.default) ? option.default[0] : option.default;
  return { ...option, type, ...(value !== undefined ? { default: value } : {}) };
}

/** The tab's data as the slice dialog reads it: single values, a line's own words on its options. */
function readTab(rawSchema: Record<string, RawOption>, rawTree: RawTree, rawRules: RawRules): SlicerFilamentData {
  const schema: ProcessSchema = Object.fromEntries(Object.entries(rawSchema).map(([key, option]) => [key, single(option)]));
  const tree: ProcessUiTree = rawTree.map((page) => ({
    ...page,
    groups: page.groups.map((group) => {
      for (const line of group.lines ?? []) {
        for (const key of line.options) {
          const option = schema[key];
          if (!option) continue;
          const label = line.labels?.[key];
          const sidetext = line.sidetexts?.[key];
          schema[key] = { ...option, ...(label ? { label } : {}), ...(sidetext ? { sidetext } : {}) };
        }
      }
      const lines = (group.lines ?? []).map(({ label, tooltip, options }) => ({ label, ...(tooltip ? { tooltip } : {}), options }));
      return { group: group.group, options: group.options, ...(lines.length > 0 ? { lines } : {}) };
    }),
  }));
  const { facts = {}, ...toggles } = rawRules;
  return { schema, tree, toggles, facts };
}

type JsonModule = { default: unknown };
const json = <T>(module: JsonModule) => module.default as T;

const DATA: Record<SlicerKind, () => Promise<[JsonModule, JsonModule, JsonModule]>> = {
  orcaslicer: () =>
    Promise.all([
      import('../data/slicer/orcaslicer/filament-schema.json'),
      import('../data/slicer/orcaslicer/filament-ui-tree.json'),
      import('../data/slicer/orcaslicer/filament-toggle-rules.json'),
    ]),
  bambu_studio: () =>
    Promise.all([
      import('../data/slicer/bambu_studio/filament-schema.json'),
      import('../data/slicer/bambu_studio/filament-ui-tree.json'),
      import('../data/slicer/bambu_studio/filament-toggle-rules.json'),
    ]),
};

const LABELS: Record<SlicerKind, () => Promise<JsonModule>> = {
  orcaslicer: () => import('../data/slicer/orcaslicer/filament-uk.json'),
  bambu_studio: () => import('../data/slicer/bambu_studio/filament-uk.json'),
};

const loaded = new Map<SlicerKind, Promise<SlicerFilamentData>>();

/** One slicer's Filament tab; a load that failed is tried again by the next caller. */
export function loadSlicerFilamentData(slicer: SlicerKind): Promise<SlicerFilamentData> {
  let data = loaded.get(slicer);
  if (!data) {
    data = DATA[slicer]().then(([schema, tree, rules]) =>
      readTab(json<Record<string, RawOption>>(schema), json<RawTree>(tree), json<RawRules>(rules)),
    );
    loaded.set(slicer, data);
    data.catch(() => loaded.delete(slicer));
  }
  return data;
}

/** The Ukrainian text of one slicer's Filament tab: its own catalogue and the reviewed supplements. */
export function loadSlicerFilamentLabels(slicer: SlicerKind): Promise<Record<string, string>> {
  return LABELS[slicer]().then((module) => json<Record<string, string>>(module));
}

/** One slicer's Filament tab, `null` while it loads, when it could not be loaded or while no slicer is named. */
export function useSlicerFilamentData(slicer: SlicerKind | null): { data: SlicerFilamentData | null; failed: boolean } {
  const [state, setState] = useState<{ slicer: SlicerKind; data: SlicerFilamentData | null; failed: boolean } | null>(null);
  useEffect(() => {
    if (slicer === null) return;
    let cancelled = false;
    loadSlicerFilamentData(slicer).then(
      (data) => {
        if (!cancelled) setState({ slicer, data, failed: false });
      },
      () => {
        if (!cancelled) setState({ slicer, data: null, failed: true });
      },
    );
    return () => {
      cancelled = true;
    };
  }, [slicer]);
  if (state === null || state.slicer !== slicer) return { data: null, failed: false };
  return { data: state.data, failed: state.failed };
}

const entries = (raw: string | string[]): string[] => (Array.isArray(raw) ? raw.map(String) : String(raw).split(','));

/**
 * The facts the tab's rules read, from the printer profile flattened by the sidecar: a value,
 * a list's length, its largest entry. A project's fact and one the profile lacks stay unknown –
 * the rule reading it then fails open.
 */
export function factValues(
  facts: Readonly<Record<string, Readonly<FactSpec>>>,
  printer: Record<string, string | string[]> | undefined,
): Record<string, SettingValue> {
  const out: Record<string, SettingValue> = {};
  if (!printer) return out;
  for (const [name, fact] of Object.entries(facts)) {
    if (fact.source !== 'printer') continue;
    const raw = printer[fact.key];
    if (raw === undefined) continue;
    if (fact.size) {
      out[name] = entries(raw).length;
    } else if (fact.max) {
      const numbers = entries(raw).map((v) => Number(v.trim())).filter((n) => Number.isFinite(n));
      if (numbers.length > 0) out[name] = Math.max(...numbers);
    } else {
      out[name] = raw;
    }
  }
  return out;
}
