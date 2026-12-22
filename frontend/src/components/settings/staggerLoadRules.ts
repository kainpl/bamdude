/**
 * How much each printer adds to its staggered-start groups, as the settings page shows and stores it.
 * The backend's rule (services/stagger_groups.load_for): the printer's own number, else its model's, else the default.
 */

import type { AppSettings, AppSettingsUpdate, Printer, PrinterLocationListItem, PrinterTag } from '../../api/client';
import { normalizeModelName } from '../../utils/printer';
import { parseIdList, parseLimitMap } from './staggerGroupIds';

export const MAX_LOAD = 100_000;

/** Any spelling of a model as one key, the backend's `model_key`. */
export function modelKey(model: string | null | undefined): string {
  return normalizeModelName(model).toUpperCase().replace(/[\s-]/g, '');
}

function readObject(raw: string | null | undefined): Record<string, unknown> | null {
  try {
    const parsed: unknown = JSON.parse(raw || '{}');
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? (parsed as Record<string, unknown>) : null;
  } catch {
    return null;
  }
}

const readable = (value: unknown): value is number =>
  typeof value === 'number' && Number.isInteger(value) && value >= 1 && value <= MAX_LOAD;

/** `{"H2D": 4}` by model key; a number that cannot be read is null, and so is the whole answer for a broken object. */
export function parseModelLoads(raw: string | null | undefined): Record<string, number | null> | null {
  const stored = readObject(raw);
  if (!stored) return null;
  return Object.fromEntries(Object.entries(stored).map(([model, value]) => [modelKey(model), readable(value) ? value : null]));
}

/** The stored object with one model set, or cleared by null; the others stay as they were. */
export function setModelLoad(raw: string | null | undefined, model: string, value: number | null): string {
  const kept = Object.entries(readObject(raw) ?? {}).filter(([name]) => modelKey(name) !== modelKey(model));
  if (value !== null) kept.push([normalizeModelName(model), value]);
  return JSON.stringify(Object.fromEntries(kept.sort(([a], [b]) => (a < b ? -1 : 1))));
}

/** What a printer without a number of its own weighs; null while its model's stored number cannot be read. */
export function inheritedLoad(model: string | null | undefined, raw: string | null | undefined, defaultLoad: number): number | null {
  const loads = parseModelLoads(raw);
  if (!loads) return null;
  const key = modelKey(model);
  return key in loads ? loads[key] : readable(defaultLoad) ? defaultLoad : null;
}

/** Leaves the loads out of a save that did not touch them: a stored one nobody can read must not refuse every other setting. */
export function dropUntouchedLoads(payload: AppSettingsUpdate, stored: Partial<AppSettings>): void {
  if (payload.stagger_default_load === stored.stagger_default_load) delete payload.stagger_default_load;
  if (payload.stagger_model_loads === stored.stagger_model_loads) delete payload.stagger_model_loads;
}

const loadOf = (printer: Printer, raw: string | undefined, defaultLoad: number) =>
  printer.stagger_load ?? inheritedLoad(printer.model, raw, defaultLoad);

/** Whether some printer weighs other than 1: the limit then counts loads, not printers. */
export function loadsUneven(printers: Printer[], raw: string | undefined, defaultLoad: number): boolean {
  return printers.some((printer) => loadOf(printer, raw, defaultLoad) !== 1);
}

export interface LoadRow {
  key: string;
  model: string;
  printers: number;
  /** The model's own number; null inherits the default. */
  own: number | null;
  /** What its printers weigh; null when the stored number cannot be read. */
  load: number | null;
}

/** One row per model of the farm, and per model that has a number. */
export function loadRows(printers: Printer[], raw: string | undefined, defaultLoad: number): LoadRow[] {
  const loads = parseModelLoads(raw);
  const names = new Map(Object.keys(readObject(raw) ?? {}).map((name) => [modelKey(name), normalizeModelName(name)]));
  const counts = new Map<string, number>();
  for (const { model } of printers) {
    const key = modelKey(model);
    if (!key) continue;
    names.set(key, normalizeModelName(model));
    counts.set(key, (counts.get(key) ?? 0) + 1);
  }
  return [...names]
    .map(([key, model]) => ({
      key,
      model,
      printers: counts.get(key) ?? 0,
      own: loads?.[key] ?? null,
      load: inheritedLoad(model, raw, defaultLoad),
    }))
    .sort((a, b) => a.model.localeCompare(b.model, undefined, { numeric: true }));
}

/** The settings the block reads, as the page's draft holds them. */
export type StaggerLoadSettings = Partial<Pick<AppSettings,
  | 'stagger_concurrent' | 'stagger_default_load' | 'stagger_model_loads'
  | 'stagger_split_by_tags' | 'stagger_group_tag_ids' | 'stagger_tag_limits'
  | 'stagger_split_by_location' | 'stagger_group_location_ids' | 'stagger_location_limits'>>;

interface Group {
  label: string | null;
  limit: number;
  members: Printer[];
}

/** The groups the draft makes, as `StaggerGroupResolver` makes them: a printer with no chosen tag or place is in all. */
function groupsOf(printers: Printer[], settings: StaggerLoadSettings, tags: PrinterTag[], places: PrinterLocationListItem[]): Group[] {
  const cap = settings.stagger_concurrent ?? 2;
  const pickedTags = settings.stagger_split_by_tags ? parseIdList(settings.stagger_group_tag_ids) : [];
  const pickedPlaces = settings.stagger_split_by_location ? parseIdList(settings.stagger_group_location_ids) : [];
  const tagAxis = tags.filter((tag) => pickedTags.includes(tag.id));
  const placeAxis = places.filter((place) => pickedPlaces.includes(place.id));
  const tagLimits = parseLimitMap(settings.stagger_tag_limits);
  const placeLimits = parseLimitMap(settings.stagger_location_limits);
  const parents = new Map(places.map((place) => [place.id, place.parent_id]));

  const ownTags = (printer: Printer) => (printer.tags ?? []).map((tag) => tag.id).filter((id) => tagAxis.some((tag) => tag.id === id));
  const ownPlace = (printer: Printer) => {
    const seen = new Set<number>();
    let id = printer.location?.id ?? null;
    while (id !== null && !seen.has(id)) {
      if (placeAxis.some((place) => place.id === id)) return id;
      seen.add(id);
      id = parents.get(id) ?? null;
    }
    return null;
  };

  const limitOf = (tag: PrinterTag | null, place: PrinterLocationListItem | null) => {
    const limits = [...(tag ? [tagLimits[tag.id] ?? cap] : []), ...(place ? [placeLimits[place.id] ?? cap] : [])];
    return limits.length ? Math.min(...limits) : cap;
  };

  return (tagAxis.length ? tagAxis : [null]).flatMap((tag) =>
    (placeAxis.length ? placeAxis : [null]).map((place) => ({
      label: [tag?.name, place?.name].filter(Boolean).join(' · ') || null,
      limit: limitOf(tag, place),
      members: printers.filter((printer) => {
        const [own, at] = [tag ? ownTags(printer) : [], place ? ownPlace(printer) : null];
        return (!tag || !own.length || own.includes(tag.id)) && (!place || at === null || at === place.id);
      }),
    })));
}

export type LoadWarning =
  | { kind: 'heavier'; group: string | null; limit: number; who: string }
  | { kind: 'idle'; group: string | null; limit: number; sum: number };

/** What is allowed yet probably not meant: a printer above its limit, a limit above all its printers together. */
export function loadWarnings(printers: Printer[], settings: StaggerLoadSettings, tags: PrinterTag[], places: PrinterLocationListItem[]): LoadWarning[] {
  const defaultLoad = settings.stagger_default_load ?? 1;
  const weigh = (printer: Printer) => loadOf(printer, settings.stagger_model_loads, defaultLoad);
  return groupsOf(printers, settings, tags, places).flatMap(({ label: group, limit, members }): LoadWarning[] => {
    const heavy = members.filter((printer) => (weigh(printer) ?? 0) > limit);
    // A printer with its own number is named itself, the others by their model.
    const who = new Set(heavy.map((printer) => (printer.stagger_load != null ? printer.name : normalizeModelName(printer.model) || printer.name)));
    if (who.size) return [...who].map((name) => ({ kind: 'heavier', group, limit, who: name }));
    const loads = members.map(weigh);
    const sum = loads.reduce<number>((total, load) => total + (load ?? Infinity), 0);
    // One printer alone can hold any limit; that says nothing about a forgotten number.
    return members.length > 1 && sum <= limit ? [{ kind: 'idle', group, limit, sum }] : [];
  });
}
