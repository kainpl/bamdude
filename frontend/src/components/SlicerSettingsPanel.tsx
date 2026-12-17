/**
 * Process-settings editor mirroring the process tab of the slicer that slices
 * – Bambu Studio's or OrcaSlicer's.
 *
 * Structure, labels, tooltips, bounds, defaults and the rules that grey out or
 * hide an option all come from data extracted from that slicer's own C++
 * sources at the sidecar's release (see `src/data/slicer/`), so the pages,
 * groups, ordering and modes match what users see in that desktop slicer
 * rather than a hand-picked subset – or the other slicer's.
 *
 * Ukrainian option text comes from that slicer's pinned gettext catalogue,
 * with reviewed supplements (see data/slicer/README.md). Text is translated
 * only for display: schema keys, enum values and overrides remain in the
 * slicer's own form. The optional catalogue never gates the form.
 *
 * Values are held sparsely: only options the user actually changed are
 * tracked, and the slice dialog sends those that differ from the preset
 * (`overridesToSend`), so a slice with an untouched panel is byte-identical to
 * one from before this panel existed.
 *
 * The same panel is the slicer's Filament tab for one filament row (G01·Н §12,
 * `tab="filament"`): its data, its catalogue, the printer profile's facts its
 * rules read, the lines that name several options at once, a group's title by
 * the settings, the Setting Overrides options' «not overridden» and the
 * options it only shows.
 */

import { Fragment, useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useSlicerSettingLabels } from '../hooks/useSlicerSettingLabels';
import { Search, RotateCcw, Loader2, ChevronDown } from 'lucide-react';

import { groupTitles, offeredChoices, toggleStates } from '../lib/slicerToggle';
import { useSlicerProcessData } from '../lib/slicerProcessData';
import { factValues, useSlicerFilamentData } from '../lib/slicerFilamentData';
import { NIL, baselineForDisplay, displaySidetext, isModified, notTaken, numericBound } from '../lib/slicerSettings';
import type { DesignRefusal, NotTaken } from '../lib/slicerSettings';
import { choiceLabel, conflictText, designRefusalText, notTakenText, optionLabel } from '../lib/slicerSettingsText';
import { conflictFix, settleSlice } from '../lib/slicerValidate';
import type { Conflict } from '../lib/slicerValidate';
import type { OptionMode, ProcessLine, ProcessOption, SettingValue } from '../types/slicerSettings';
import { FILAMENT_SLOT_OPTIONS, offersMixes } from '../utils/processFilamentSlots';
import type { DesignOverride } from '../types/plates';
import type { SlicerPresetValuesReason } from '../api/client';
import type { SlicerKind } from '../hooks/useSlicerHealth';

interface Props {
  /**
   * The slicer this slice runs on: its options, pages, modes and rules are
   * the panel's. `null` while the dialog does not know it yet.
   */
  slicer: SlicerKind | null;
  /** The slicer tab shown: its process tab, or its Filament tab for one filament row (G01·Н §12). */
  tab?: 'process' | 'filament';
  /** The printer profile flattened by the sidecar: the facts the Filament tab's rules read. */
  printerValues?: Record<string, string | string[]>;
  /** A line said under an option's row (the Filament tab: each possible variant's value). */
  rowNotes?: Record<string, string>;
  /** The controls' id prefix, distinct for each panel the dialog shows at once. */
  idPrefix?: string;
  values: Record<string, SettingValue>;
  /**
   * Reports the panel's editing state. The slice dialog serialises what it
   * sends from it through the same slicer's schema (`overridesToSend`), at the
   * moment it reads it, so a change of preset or of slicer leaves no stale
   * serialised copy behind. `changed` names the option a person set, even to
   * the value it held: that value is set under this slicer from then on.
   */
  onChange: (values: Record<string, SettingValue>, changed?: string) => void;
  /**
   * Which slicer each value was set under. A value the other slicer writes
   * alike for something else (`NAMED_ALIKE`) is then not this slicer's, and
   * its row says so and offers to use it here.
   */
  valuesSetUnder?: Record<string, SlicerKind>;
  disabled?: boolean;
  /**
   * Process settings the source 3MF's designer moved off the stock preset
   * (#2622), as recorded by BambuStudio in `different_settings_to_system`.
   *
   * These are shown inline against the options they belong to rather than in a
   * list of their own, so there is one place to see what this slice will use.
   * Their *values* are not routed through this component: the backend reads
   * them straight out of the file, which keeps settings faithful even for keys
   * outside the option schema we vendor. All this panel decides is which of
   * them are switched on.
   */
  sourceOverrides?: DesignOverride[];
  /** Which source-override keys are currently switched on. */
  sourceSelected?: Set<string>;
  onToggleSource?: (key: string, on: boolean) => void;
  /**
   * The slicer that wrote the file's settings, `null` when the file does not
   * say: a value the two slicers read differently is used only under that one.
   */
  sourceSlicer?: SlicerKind | null;
  /** The picked printer's nozzle diameters, which the slicer holds the line widths to; unknown when absent. */
  nozzleDiameters?: number[];
  /** The printer preset's own nozzle (`printer_variant`), when it names one. */
  primaryNozzle?: number;
  /**
   * The filaments picked on the slice dialog's left-hand side, in slot order.
   *
   * A handful of options select *which filament* prints a given feature —
   * supports, outer walls, infill. The slicer stores those as a plain integer
   * where 0 means "whatever filament the region already uses" and 1..N is a
   * slot. A bare number field makes the user count their own AMS slots, so
   * when this is supplied those options become a dropdown of the actual
   * picks instead.
   */
  filamentChoices?: FilamentChoice[];
  /**
   * The picked process preset's effective values, flattened by the sidecar.
   * Used as the baseline an untouched field shows and a revert returns to.
   * Empty when unavailable, in which case the panel falls back to the option
   * schema's compiled-in defaults and says the values are indicative.
   */
  presetValues?: Record<string, SettingValue>;
  /** False when the preset's values could not be fetched. */
  presetValuesResolved?: boolean;
  /**
   * Why they could not be fetched, so the notice can name a fix. Left
   * unset while the fetch is still in flight.
   */
  presetValuesReason?: SlicerPresetValuesReason;
}

export interface FilamentChoice {
  /** 1-based slot index, matching the integer the slicer stores. */
  index: number;
  /** Preset name, or a fallback when the slot has no pick yet. */
  label: string;
  /** Slot colour from the source plate, for the swatch. */
  color?: string;
  /** A mixed filament of the project (G01·Н §9): offered only where the slicer's own GUI offers one. */
  mix?: boolean;
}

/** Visibility tiers, in increasing order of how much they reveal. */
const MODES: OptionMode[] = ['simple', 'advanced', 'expert'];
const MODE_RANK: Record<string, number> = { simple: 0, advanced: 1, expert: 2, develop: 3 };

export default function SlicerSettingsPanel({
  slicer,
  tab = 'process',
  printerValues,
  rowNotes,
  idPrefix = 'slicer-opt',
  values,
  onChange,
  valuesSetUnder,
  disabled = false,
  sourceOverrides = [],
  sourceSelected,
  onToggleSource,
  sourceSlicer = null,
  nozzleDiameters,
  primaryNozzle,
  filamentChoices,
  presetValues,
  presetValuesResolved = true,
  presetValuesReason,
}: Props) {
  const { t } = useTranslation();
  const localize = useSlicerSettingLabels(true, slicer, tab);
  // The extracted data has no business in the main bundle – it is only
  // needed once someone opens this panel, and only the slicing slicer's.
  const processData = useSlicerProcessData(tab === 'process' ? slicer : null);
  const filamentData = useSlicerFilamentData(tab === 'filament' ? slicer : null);
  const { data, failed } = tab === 'filament' ? filamentData : processData;
  // What the Filament tab's rules read that is no option of it: the printer profile's facts.
  const facts = useMemo(
    () => (tab === 'filament' && filamentData.data ? factValues(filamentData.data.facts, printerValues) : {}),
    [tab, filamentData.data, printerValues],
  );
  const origin = useMemo(() => ({ slicer, setUnder: valuesSetUnder }), [slicer, valuesSetUnder]);
  const [chosenMode, setMode] = useState<OptionMode>('simple');
  const [page, setPage] = useState<string | null>(null);
  const [query, setQuery] = useState('');

  // The tiers this slicer's tab has: Bambu Studio's process tab is simple and
  // advanced only, OrcaSlicer's adds expert. A tier chosen under the other
  // slicer reads as the nearest one this slicer has.
  const treeKeys = useMemo(
    () => new Set(data ? data.tree.flatMap((p) => p.groups.flatMap((g) => g.options)) : []),
    [data],
  );
  const modes = useMemo(
    () => (data ? MODES.filter((m) => [...treeKeys].some((key) => data.schema[key]?.mode === m)) : []),
    [data, treeKeys],
  );
  const mode = modes.includes(chosenMode)
    ? chosenMode
    : (modes.filter((m) => MODE_RANK[m] <= MODE_RANK[chosenMode]).at(-1) ?? modes[0] ?? 'simple');

  // Every value judged as the slice dialog judges it before it sends
  // (`settleSlice`): what this slicer takes of the panel and of the file, and
  // what a combination its `validate` refuses holds back.
  const baselineKnown = presetValuesResolved && presetValues !== undefined;
  const settled = useMemo(
    () =>
      data
        ? settleSlice({
            schema: data.schema,
            checks: data.toggles.validate ?? [],
            values,
            baseline: presetValues,
            baselineKnown,
            origin,
            design: { offered: sourceOverrides, selected: sourceSelected, slicer: sourceSlicer },
            nozzles: nozzleDiameters,
            primaryNozzle,
          })
        : null,
    [
      data,
      values,
      presetValues,
      baselineKnown,
      origin,
      sourceOverrides,
      sourceSelected,
      sourceSlicer,
      nozzleDiameters,
      primaryNozzle,
    ],
  );

  // What this slice will actually run with, in the precedence the rows display:
  // the picked preset underneath, the designer's value for each key that is
  // switched on, anything typed here on top. A value this slicer does not take
  // is not sent, and neither is one a refused combination holds back, so
  // neither is part of what the slice runs with.
  const effectiveValues = useMemo(() => settled?.effective ?? {}, [settled]);
  // The rules read the printer's facts beside what the slice runs with.
  const ruleValues = useMemo(() => ({ ...facts, ...effectiveValues }), [facts, effectiveValues]);

  // The slicer's own `enable_if` rules, read against that rather than against
  // `values` alone (upstream b1f5ec96, #2942). `values` holds only what was
  // typed here and the reader falls back to the SCHEMA default for the rest,
  // so a preset with supports on read as `enable_support: false` and greyed
  // out the whole Support page while the slice ran supports.
  // A hidden option (`toggle_line`) is left out the way the slicer leaves it
  // out; a greyed one (`toggle_field`) stays in view, unavailable.
  const { off, hidden } = useMemo(
    () =>
      data
        ? toggleStates(ruleValues, data.schema, data.toggles)
        : { off: new Set<string>(), hidden: new Set<string>() },
    [data, ruleValues],
  );
  // A group's title as the slicer's tab gives it under these settings.
  const titles = useMemo(
    () => (data ? groupTitles(ruleValues, data.schema, data.toggles) : new Map<string, string>()),
    [data, ruleValues],
  );

  // The choices the slicer's tab narrows by another setting (Support style by
  // the support type), read against what the slice runs with.
  const offered = useMemo(
    () => (data ? offeredChoices(ruleValues, data.schema, data.toggles) : new Map<string, string[]>()),
    [data, ruleValues],
  );

  const sourceByKey = useMemo(
    () => new Map(sourceOverrides.map((o) => [o.key, o])),
    [sourceOverrides],
  );

  // Source overrides for keys this slicer's tab does not show. They still
  // apply — the backend reads their values from the file — so they get a group
  // of their own rather than being dropped from view.
  const unlistedSource = useMemo(() => {
    if (!data) return [];
    return sourceOverrides.filter((o) => !treeKeys.has(o.key));
  }, [data, sourceOverrides, treeKeys]);

  const setValue = (key: string, value: SettingValue | undefined) => {
    const next = { ...values };
    if (value === undefined) delete next[key];
    else next[key] = value;
    onChange(next, key);
  };

  // Search cuts across every page; without a query we show the selected page.
  const visiblePages = useMemo(() => {
    if (!data) return [];
    // Underscores and spaces are interchangeable so "outer wall speed" finds
    // `outer_wall_speed`. That matters more than it looks: several labels are
    // only meaningful with their group ("Outer wall" under Speed), so the key
    // is often the only place the full phrase appears.
    const flatten = (s: string) => s.toLowerCase().replace(/[_\s]+/g, ' ').trim();
    const needle = flatten(query);
    const withinMode = (key: string) => MODE_RANK[data.schema[key]?.mode ?? 'expert'] <= MODE_RANK[mode];
    // A hidden option still shows while it carries something of this slice –
    // a value typed here or the designer's – so it can be seen and undone.
    const shown = (key: string) => !hidden.has(key) || values[key] !== undefined || sourceByKey.has(key);
    const matches = (key: string, group: string, page: string, line?: ProcessLine) => {
      if (!needle) return true;
      const opt = data.schema[key];
      // Group and page are matched too, so "speed" lists the Speed page's
      // options rather than only the handful with "speed" in their label –
      // and the line an option stands in («Nozzle»: Other layers).
      const haystack = [key, opt?.label ?? '', opt?.tooltip ?? '', group, page,
        localize(opt?.label ?? ''), localize(opt?.tooltip ?? ''), localize(group), localize(page),
        line?.label ?? '', localize(line?.label ?? ''),
        ...(opt?.enum_labels ?? []), ...(opt?.enum_labels ?? []).map(localize)];
      return haystack.some((h) => flatten(h).includes(needle));
    };

    return data.tree
      .map((p) => ({
        ...p,
        groups: p.groups
          .map((g) => ({
            ...g,
            options: g.options.filter(
              (k) => withinMode(k) && shown(k) && matches(k, g.group, p.page, g.lines?.find((l) => l.options.includes(k))),
            ),
          }))
          .filter((g) => g.options.length > 0),
      }))
      .filter((p) => p.groups.length > 0);
  }, [data, mode, query, localize, hidden, values, sourceByKey]);

  const activePage = useMemo(() => {
    if (visiblePages.length === 0) return null;
    if (query.trim()) return null; // Searching shows every match, not one page.
    return visiblePages.find((p) => p.page === page) ?? visiblePages[0];
  }, [visiblePages, page, query]);

  // What «Reset» clears: this slicer's options a person changed, a value it does
  // not take among them. The values of options only the other slicer has stay
  // for a switch back.
  const resettable = useMemo(() => {
    if (!data) return [];
    return Object.entries(values)
      .filter(([k, v]) => data.schema[k] && v !== '' && (notTaken(data.schema, k, v, origin) !== null || isModified(data.schema[k], v, settled?.base[k])))
      .map(([k]) => k);
  }, [data, values, settled, origin]);
  const resetAll = () => {
    if (!data) return;
    onChange(Object.fromEntries(Object.entries(values).filter(([k]) => !data.schema[k])));
  };

  if (!data && failed) {
    return (
      <p className="py-8 text-center text-sm text-bambu-gray">
        {t('slicerSettings.loadFailed', "The slicer's settings could not be loaded. Reopen the dialog to try again.")}
      </p>
    );
  }

  if (!data) {
    return (
      <div className="flex items-center justify-center gap-2 py-8 text-sm text-bambu-gray">
        <Loader2 className="w-4 h-4 animate-spin" />
        {t('slicerSettings.loading', 'Loading slicer settings...')}
      </div>
    );
  }

  const shownPages = activePage ? [activePage] : visiblePages;
  const label = (key: string) => optionLabel(t, data.schema, key, localize);
  const choice = (key: string, value: string) => choiceLabel(data.schema, key, value, localize);
  // A combination stands once in the notice: as set, and still refused once
  // what it held back is gone.
  const signature = (c: Conflict) => `${c.kind}:${c.keys.join(',')}`;
  const conflicts = settled?.conflicts ?? [];
  const stillRefused = new Set((settled?.remaining ?? []).map(signature));
  const notices = [
    ...conflicts,
    ...(settled?.remaining ?? []).filter((c) => !conflicts.some((s) => signature(s) === signature(c))),
  ];
  const applyFix = (fix: Record<string, SettingValue>) => onChange({ ...values, ...fix }, Object.keys(fix)[0]);

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2">
        <div className="flex overflow-hidden rounded border border-bambu-dark-tertiary">
          {modes.map((m) => (
            <button
              key={m}
              type="button"
              onClick={() => setMode(m)}
              disabled={disabled}
              className={`px-2.5 py-1 text-xs capitalize transition-colors ${
                mode === m ? 'bg-bambu-green text-white' : 'text-bambu-gray hover:text-white'
              }`}
            >
              {t(`slicerSettings.mode.${m}`, m)}
            </button>
          ))}
        </div>

        <div className="relative flex-1 min-w-[10rem]">
          <Search className="absolute left-2 top-1/2 -translate-y-1/2 w-3.5 h-3.5 text-bambu-gray" />
          <input
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            disabled={disabled}
            placeholder={t('slicerSettings.searchPlaceholder', 'Search settings')}
            className="w-full rounded border border-bambu-dark-tertiary bg-bambu-dark pl-7 pr-2 py-1 text-xs text-white placeholder:text-bambu-gray/60 focus:border-bambu-green focus:outline-none disabled:opacity-40"
          />
        </div>

        {resettable.length > 0 && (
          <button
            type="button"
            onClick={resetAll}
            disabled={disabled}
            className="flex items-center gap-1 text-xs text-bambu-gray hover:text-white"
          >
            <RotateCcw className="w-3 h-3" />
            {t('slicerSettings.resetAll', 'Reset {{count}}', { count: resettable.length })}
          </button>
        )}
      </div>

      {!presetValuesResolved && (
        <p className="rounded border border-amber-300 bg-amber-50 px-2 py-1 text-[0.7rem] text-amber-800 dark:border-amber-700/40 dark:bg-amber-900/20 dark:text-amber-200">
          {presetValuesReason === 'sidecar_outdated'
            ? t(
                'slicerSettings.presetValuesOutdatedSidecar',
                "Showing slicer defaults: your slicer sidecar is older than this feature and can't report a preset's values. Update the sidecar image to see them. Anything you don't change still uses the preset.",
              )
            : presetValuesReason === 'not_configured'
              ? t(
                  'slicerSettings.presetValuesNotConfigured',
                  "Showing slicer defaults: no slicer sidecar is configured, so a preset's values can't be read. Anything you don't change still uses the preset.",
                )
              : presetValuesReason === 'sidecar_unavailable'
                ? t(
                    'slicerSettings.presetValuesSidecarUnavailable',
                    "Showing slicer defaults: the slicer sidecar did not answer, so a preset's values can't be read. Anything you don't change still uses the preset.",
                  )
                : t(
                    'slicerSettings.presetValuesUnavailable',
                    "Showing slicer defaults: the picked preset's own values could not be read. Anything you don't change still uses the preset.",
                  )}
        </p>
      )}

      {/* What the slicer's `validate` refuses of a combination: the values of
          the panel or the file in it are held back, the rest is said, each
          with the values that mend it where the slicer names them. */}
      {notices.length > 0 && settled && (
        <div className="flex flex-col gap-1 rounded border border-amber-300 bg-amber-50 px-2 py-1 text-[0.7rem] text-amber-800 dark:border-amber-700/40 dark:bg-amber-900/20 dark:text-amber-200">
          {notices.map((c) => {
            const held = c.keys.filter((k) => settled.held.has(k));
            const fix = conflictFix(c);
            return (
              <p key={signature(c)}>
                {/* Unknown preset: a combination this slice's own values make alone is held; the rest may refuse. */}
                {!baselineKnown && held.length === 0 && `${t('slicerSettings.conflict.mayRefuse')} `}
                {conflictText(t, c, label, choice)}
                {held.length > 0 && ` ${t('slicerSettings.conflict.held', { options: held.map(label).join(', ') })}`}
                {baselineKnown && stillRefused.has(signature(c)) && ` ${t('slicerSettings.conflict.refused')}`}
                {fix && (
                  <button
                    type="button"
                    onClick={() => applyFix(fix)}
                    disabled={disabled}
                    className="ml-1 underline hover:text-white disabled:opacity-40"
                  >
                    {c.kind === 'full_density_pattern' && c.fix
                      ? t('slicerSettings.conflict.usePattern', { pattern: choice(c.keys[1], c.fix) })
                      : t('slicerSettings.conflict.setNeeds')}
                  </button>
                )}
              </p>
            );
          })}
        </div>
      )}

      {!query.trim() && (
        <div className="flex flex-wrap gap-1">
          {visiblePages.map((p) => (
            <button
              key={p.page}
              type="button"
              onClick={() => setPage(p.page)}
              disabled={disabled}
              className={`px-2 py-1 text-xs rounded transition-colors ${
                activePage?.page === p.page ? 'bg-bambu-dark-tertiary text-white' : 'text-bambu-gray hover:text-white'
              }`}
            >
              {localize(p.page)}
            </button>
          ))}
        </div>
      )}

      {shownPages.length === 0 ? (
        <p className="py-4 text-center text-xs text-bambu-gray">
          {t('slicerSettings.noMatches', 'No settings match this search.')}
        </p>
      ) : (
        // Taller once the panel has a column of its own; the narrow cap keeps
        // it from swallowing the single-column stack on small screens.
        <div className="flex flex-col gap-4 max-h-[22rem] lg:max-h-[58vh] overflow-y-auto pr-1">
          {shownPages.map((p) => (
            <div key={p.page} className="flex flex-col gap-3">
              {query.trim() && <p className="text-[0.7rem] uppercase tracking-wide text-bambu-gray/70">{localize(p.page)}</p>}
              {p.groups.map((g) => (
                <fieldset key={`${p.page}:${g.group}`} className="flex flex-col gap-1.5">
                  <legend className="mb-1 text-xs font-medium text-white">{localize(titles.get(g.group) ?? g.group)}</legend>
                  {g.options.map((key) => {
                    // A line names its options once, above the first of them shown.
                    const line = g.lines?.find((l) => l.options.includes(key));
                    const lineHead = line !== undefined && g.options.find((k) => line.options.includes(k)) === key;
                    return (
                    <Fragment key={key}>
                    {lineHead && (
                      <p className="text-xs text-bambu-gray" data-hint={line.tooltip ? localize(line.tooltip) : undefined}>
                        {localize(line.label)}
                      </p>
                    )}
                    <div className={line ? 'pl-3' : undefined}>
                    <OptionRow
                      idPrefix={idPrefix}
                      localize={localize}
                      optionKey={key}
                      option={data.schema[key]}
                      value={values[key]}
                      refusal={values[key] === undefined || values[key] === '' ? null : notTaken(data.schema, key, values[key], origin)}
                      onChange={(v) => setValue(key, v)}
                      onUseHere={() => onChange(values, key)}
                      disabled={disabled || off.has(key) || data.schema[key].read_only === true}
                      disabledBySlicer={off.has(key)}
                      formDisabled={disabled}
                      source={sourceByKey.get(key)}
                      sourceOn={sourceSelected?.has(key) ?? false}
                      sourceRefusal={settled?.designRefusals[key] ?? null}
                      held={settled?.held.has(key) ?? false}
                      onToggleSource={onToggleSource}
                      filamentChoices={FILAMENT_SLOT_OPTIONS.has(key) ? filamentChoices : undefined}
                      filamentMixes={offersMixes(slicer, key)}
                      presetValue={presetValues?.[key]}
                      baseValue={settled?.base[key]}
                      offered={offered.get(key)}
                      note={rowNotes?.[key]}
                    />
                    </div>
                    </Fragment>
                    );
                  })}
                </fieldset>
              ))}
            </div>
          ))}

          {/* Source-file settings the vendored schema has no entry for: they
              still apply (the backend reads their values from the file), so
              they get a plain key/value group rather than disappearing from a
              panel that claims to show what this slice will use. */}
          {unlistedSource.length > 0 && !query.trim() && (
            <fieldset className="flex flex-col gap-1.5">
              <legend className="mb-1 text-xs font-medium text-white">
                {t('slicerSettings.otherFromFile', 'Other settings from this file')}
              </legend>
              {unlistedSource.map((o) => (
                <label key={o.key} className="flex items-center gap-2 text-xs cursor-pointer">
                  <input
                    type="checkbox"
                    checked={sourceSelected?.has(o.key) ?? false}
                    disabled={disabled || !onToggleSource}
                    onChange={(e) => onToggleSource?.(o.key, e.target.checked)}
                    className="accent-bambu-green shrink-0 cursor-pointer disabled:opacity-40"
                  />
                  <span className="min-w-0 flex-1 truncate">
                    <span className="font-mono text-bambu-gray">{o.key}</span>
                    <span className="ml-1.5 text-white">{formatSourceValue(o.value)}</span>
                  </span>
                  {(o.printer_coupled || o.preset_defining) && (
                    <span className="shrink-0 rounded bg-amber-100 px-1 py-0.5 text-[10px] text-amber-700 dark:bg-amber-500/20 dark:text-amber-400">
                      {o.printer_coupled
                        ? t('slicerSettings.fromFilePrinterCoupled', "designer's printer")
                        : t('slicerSettings.fromFileOverridesPreset')}
                    </span>
                  )}
                  {sourceSelected?.has(o.key) && (settled?.designRefusals[o.key] || settled?.held.has(o.key)) && (
                    <span className="shrink-0 text-[0.65rem] text-amber-500 dark:text-amber-400">
                      {settled.designRefusals[o.key]
                        ? designRefusalText(t, settled.designRefusals[o.key], formatSourceValue(o.value))
                        : t('slicerSettings.fileValueHeld', { value: formatSourceValue(o.value) })}
                    </span>
                  )}
                </label>
              ))}
            </fieldset>
          )}
        </div>
      )}
    </div>
  );
}

interface RowProps {
  idPrefix: string;
  localize: (source: string) => string;
  optionKey: string;
  option: ProcessOption;
  value: SettingValue | undefined;
  onChange: (value: SettingValue | undefined) => void;
  disabled: boolean;
  /** Greyed because the slicer's own rules turn it off, not because the form is busy. */
  disabledBySlicer: boolean;
  /**
   * The panel-wide disabled state, without the slicer's per-option rules.
   *
   * Gates the "from file" tick, which answers a different question from the
   * control beside it: not "is this option in play" but "where does its value
   * come from". Folding the two together is what left a ticked source setting
   * applied to the slice and impossible to clear (upstream b1f5ec96, #2942).
   */
  formDisabled: boolean;
  /** Set when the source file's designer moved this option off the stock preset. */
  source?: DesignOverride;
  sourceOn?: boolean;
  onToggleSource?: (key: string, on: boolean) => void;
  /** Set only for options whose integer value names a filament slot. */
  filamentChoices?: FilamentChoice[];
  /** Whether the slicer offers a mixed filament for this option. */
  filamentMixes?: boolean;
  /** The picked preset's value for this option, when known. */
  presetValue?: SettingValue;
  /** Why this slicer does not take `value` (`notTaken`), or `null`: a value it does not take is shown, said and never sent. */
  refusal: NotTaken | null;
  /** Why this slicer does not take the file's value (`designNotTaken`), or `null`. */
  sourceRefusal?: DesignRefusal | null;
  /** The row's value – the panel's or the file's – is held back by a combination the slicer refuses. */
  held?: boolean;
  /** What a value set here changes: the preset's, or the file's value where it is ticked and taken. */
  baseValue?: SettingValue;
  /** Sets the value as it is under this slicer: for a value set under the other slicer, which reads it as something else. */
  onUseHere: () => void;
  /** The choices the slicer offers now, where its tab narrows them; else every choice. */
  offered?: string[];
  /** A line said under the row. */
  note?: string;
}

function OptionRow({
  idPrefix,
  localize,
  optionKey,
  option,
  value,
  refusal,
  sourceRefusal = null,
  held = false,
  baseValue,
  onUseHere,
  onChange,
  disabled,
  disabledBySlicer,
  formDisabled,
  source,
  sourceOn = false,
  onToggleSource,
  filamentChoices,
  filamentMixes = false,
  presetValue,
  offered,
  note,
}: RowProps) {
  const { t } = useTranslation();
  // A value this slicer does not take – set under the other slicer, outside
  // this slicer's range, or typed but not yet a value – stays in the field and
  // is said, never sent.
  const notTaken = refusal !== null;
  const modified = !notTaken && isModified(option, value, baseValue ?? presetValue);
  const unit = displaySidetext(option);
  // What this slice will actually use, in precedence order: a value typed here
  // wins, then the designer's value if it is switched on, then the preset's own
  // (or the schema default when the preset's values are unavailable).
  // A file's value this slicer does not take, or one a refused combination
  // holds back, is not what the slice uses: the preset's is.
  const fileValueUsed = sourceOn && source && !sourceRefusal && !held;
  const current =
    value !== undefined
      ? String(value)
      : fileValueUsed
        ? formatSourceValue(source.value)
        : baselineForDisplay(option, presetValue);
  // A Setting Overrides option left to the printer (G01·Н §12): its third state.
  const notOverridden = option.nullable === true && current === NIL;
  const optionName = localize(option.label || optionKey);
  const control = (
    <OptionControl
      id={`${idPrefix}-${optionKey}`}
      option={option}
      localize={localize}
      current={current}
      onChange={onChange}
      disabled={disabled}
      filamentChoices={filamentChoices}
      filamentMixes={filamentMixes}
      offered={offered}
    />
  );

  return (
    <div>
    <div className="flex items-center gap-2 group" data-hint={option.tooltip ? localize(option.tooltip) : undefined}>
      {/* Label takes the slack; the control group is a fixed width anchored to
          the right edge. Fixed widths on the control *and* the unit are what
          keep that column straight — sizing either to content makes each row's
          input land at a different x. */}
      <label
        htmlFor={`${idPrefix}-${optionKey}`}
        className={`flex min-w-0 flex-1 items-center gap-1 text-xs ${disabledBySlicer ? 'text-bambu-gray/40' : 'text-bambu-gray'}`}
      >
        {/* Own title: a fixed column truncates more than the old flex-1 label
            did, and the row's title carries the tooltip, not the name. */}
        <span className="truncate" data-hint={localize(option.label || optionKey)}>
          {localize(option.label || optionKey)}
        </span>
        {modified && <span className="shrink-0 text-bambu-green" aria-hidden="true">•</span>}
        {source && (
          <span
            className={`shrink-0 rounded px-1 py-0.5 text-[10px] ${
              source.printer_coupled || source.preset_defining
                ? 'bg-amber-100 text-amber-700 dark:bg-amber-500/20 dark:text-amber-400'
                : 'bg-bambu-green/15 text-bambu-green'
            }`}
            data-hint={
              source.printer_coupled
                ? t('slicerSettings.fromFilePrinterCoupledHint', "Tuned for the printer this file was designed for -- may be wrong or out of range on yours.")
                : source.preset_defining
                  ? t('slicerSettings.fromFileOverridesPresetHint', {
                      value: formatSourceValue(source.value),
                      preset: baselineForDisplay(option, presetValue),
                    })
                  : t('slicerSettings.fromFileHint', "The designer changed this in the source file. Its value is {{value}}.", { value: formatSourceValue(source.value) })
            }
          >
            {source.printer_coupled
              ? t('slicerSettings.fromFilePrinterCoupled', "designer's printer")
              : source.preset_defining
                ? t('slicerSettings.fromFileOverridesPreset')
                : t('slicerSettings.fromFile', 'from file')}
          </span>
        )}
      </label>

      <div className="flex shrink-0 items-center gap-1.5">
        {/* The "use the file's value" tick comes *before* the control it
            qualifies, as a checkbox that gates a field conventionally does —
            it used to sit past the unit, out at the right edge, reading as
            unrelated to the field. The slot is reserved on every row so rows
            with and without a source override keep the control column
            straight. */}
        <span className="flex w-3 shrink-0 justify-center">
          {source && onToggleSource && (
            <input
              type="checkbox"
              checked={sourceOn}
              disabled={formDisabled}
              onChange={(e) => onToggleSource(optionKey, e.target.checked)}
              aria-label={t('slicerSettings.useFromFile', "Use the source file's value for {{option}}", {
                option: localize(option.label || optionKey),
              })}
              data-hint={t('slicerSettings.useFromFile', "Use the source file's value for {{option}}", {
                option: localize(option.label || optionKey),
              })}
              className="accent-bambu-green w-3 h-3 cursor-pointer disabled:opacity-40"
            />
          )}
        </span>
        <div className="w-40">
          {option.nullable ? (
            <div className="flex items-center gap-1.5">
              <input
                type="checkbox"
                checked={!notOverridden}
                disabled={disabled}
                // Ticked, the option takes a value of its own; unticked, the printer's holds.
                onChange={(e) => onChange(e.target.checked ? (option.default ?? '') : NIL)}
                aria-label={t('slicerSettings.overrideOption', { option: optionName })}
                data-hint={t('slicerSettings.overrideOption', { option: optionName })}
                className="accent-bambu-green w-3 h-3 shrink-0 cursor-pointer disabled:opacity-40"
              />
              {notOverridden ? (
                <span id={`${idPrefix}-${optionKey}`} className="truncate text-xs text-bambu-gray">
                  {t('slicerSettings.notOverridden')}
                </span>
              ) : (
                control
              )}
            </div>
          ) : (
            control
          )}
        </div>
        {/* Fixed width so the control column stays straight, but wide enough
            for the longest unit in the schema ("mm/s² or %") — a narrower cap
            truncated those to "mm o...". Rendered even when empty so rows
            without a unit keep the revert button aligned. */}
        <span className="w-16 shrink-0 whitespace-nowrap text-[0.65rem] text-bambu-gray/60">{unit ? localize(unit) : ''}</span>
        <button
          type="button"
          onClick={() => onChange(undefined)}
          disabled={disabled || !(modified || notTaken)}
          aria-label={t('slicerSettings.resetOption', 'Reset to default')}
          className={`p-0.5 transition-opacity ${modified || notTaken ? 'text-bambu-gray hover:text-white' : 'opacity-0 pointer-events-none'}`}
        >
          <RotateCcw className="w-3 h-3" />
        </button>
      </div>
    </div>
    {note && <p className="mt-0.5 text-right text-[0.65rem] text-bambu-gray">{note}</p>}
    {refusal && (
      <p className="mt-0.5 text-right text-[0.65rem] text-amber-500 dark:text-amber-400">
        {notTakenText(t, refusal, formatSourceValue(value))}
        {refusal.reason === 'meaning' && (
          <button type="button" onClick={onUseHere} disabled={disabled} className="ml-1 underline hover:text-white disabled:opacity-40">
            {t('slicerSettings.useValueHere')}
          </button>
        )}
      </p>
    )}
    {!refusal && value === undefined && sourceOn && source && sourceRefusal && (
      <p className="mt-0.5 text-right text-[0.65rem] text-amber-500 dark:text-amber-400">
        {designRefusalText(t, sourceRefusal, formatSourceValue(source.value))}
      </p>
    )}
    {!refusal && held && (value !== undefined || (sourceOn && source && !sourceRefusal)) && (
      <p className="mt-0.5 text-right text-[0.65rem] text-amber-500 dark:text-amber-400">
        {value !== undefined || !source
          ? t('slicerSettings.heldByCombination')
          : t('slicerSettings.fileValueHeld', { value: formatSourceValue(source.value) })}
      </p>
    )}
    </div>
  );
}

/**
 * Render a value read out of the source file. Bambu's process config stores
 * everything as strings or arrays of strings, so this only has to flatten
 * arrays — no unit or type interpretation, which would rot against every
 * slicer release.
 */
function formatSourceValue(value: unknown): string {
  if (Array.isArray(value)) return value.map((v) => String(v)).join(', ');
  if (value == null) return '';
  return String(value);
}

interface ControlProps {
  localize: (source: string) => string;
  id: string;
  option: ProcessOption;
  current: string;
  onChange: (value: SettingValue | undefined) => void;
  disabled: boolean;
  filamentChoices?: FilamentChoice[];
  filamentMixes?: boolean;
  offered?: string[];
}

function OptionControl({
  id,
  option,
  current,
  onChange,
  disabled,
  filamentChoices,
  filamentMixes = false,
  localize,
  offered,
}: ControlProps) {
  const { t } = useTranslation();
  // Theme tokens rather than raw black/white: bambu-dark and
  // bambu-dark-tertiary are CSS variables that follow the active theme, and
  // `text-white` is remapped to --text-primary in index.css.
  const inputClass =
    'w-full rounded border border-bambu-dark-tertiary bg-bambu-dark px-1.5 py-0.5 text-xs text-white focus:border-bambu-green focus:outline-none disabled:opacity-40';

  // Filament-slot pickers come before the generic branches: the value is an
  // integer, but offering a spinner over "1, 2, 3" makes the user map slot
  // numbers to their own AMS by hand.
  if (filamentChoices && filamentChoices.length > 0) {
    // A mix only where the slicer offers one; a mix the value already names stays, so the
    // control never shows another value than the one it holds.
    const choices = filamentChoices.filter((c) => !c.mix || filamentMixes || String(c.index) === current);
    const selected = choices.find((c) => String(c.index) === current);
    return (
      <div className="relative w-full">
        <select
          id={id}
          value={current}
          onChange={(e) => onChange(e.target.value)}
          disabled={disabled}
          className={`${inputClass} w-full cursor-pointer appearance-none pr-5`}
          // The full name rarely fits in the control, so the hover carries it.
          data-hint={selected?.label}
        >
          {/* 0 is the slicer's "no specific filament — use the region's own". */}
          <option value="0">{t('slicerSettings.filamentDefault', 'Default')}</option>
          {choices.map((choice) => (
            <option key={choice.index} value={String(choice.index)}>
              {choice.index}: {choice.label}
            </option>
          ))}
        </select>
        <ChevronDown className="pointer-events-none absolute right-1.5 top-1/2 h-3 w-3 -translate-y-1/2 text-bambu-gray" />
      </div>
    );
  }

  if (option.type === 'coBool') {
    return (
      <input
        id={id}
        type="checkbox"
        checked={current === '1' || current === 'true'}
        onChange={(e) => onChange(e.target.checked)}
        disabled={disabled}
        className="accent-bambu-green w-3.5 h-3.5 cursor-pointer disabled:opacity-40"
      />
    );
  }

  if (option.type === 'coEnum' && option.enum_values) {
    // Native select chrome is replaced the same way as everywhere else in
    // BamDude: appearance-none plus our own chevron, so the control matches
    // the app in both themes instead of whatever the browser paints.
    return (
      <div className="relative w-full">
        <select
          id={id}
          value={current}
          onChange={(e) => onChange(e.target.value)}
          disabled={disabled}
          className={`${inputClass} w-full cursor-pointer appearance-none pr-5`}
        >
          {/* A value set under the other slicer that this one has no choice for is shown as it is. */}
          {!option.enum_values.includes(current) && <option value={current}>{current}</option>}
          {/* Where the slicer narrows the choices, the rest are not offered – the current one stays, as the slicer keeps it. */}
          {option.enum_values.map((v, i) =>
            !offered || offered.includes(v) || v === current ? (
              <option key={v} value={v}>
                {localize(option.enum_labels?.[i] ?? v)}
              </option>
            ) : null,
          )}
        </select>
        <ChevronDown className="pointer-events-none absolute right-1.5 top-1/2 h-3 w-3 -translate-y-1/2 text-bambu-gray" />
      </div>
    );
  }

  if (option.type === 'coInt' || option.type === 'coFloat' || option.type === 'coPercent') {
    return (
      <input
        id={id}
        type="number"
        value={current.replace('%', '')}
        min={numericBound(option.min)}
        max={numericBound(option.max)}
        step={option.type === 'coInt' ? 1 : 'any'}
        // An empty field is kept as an empty string rather than dropped.
        // Dropping it would fall the input straight back to the default, so
        // clearing a value to retype it would silently append to the old one.
        // Empty never counts as modified, so nothing is sent for it either way;
        // the revert button is what actually removes the key.
        onChange={(e) => onChange(e.target.value)}
        disabled={disabled}
        className={inputClass}
      />
    );
  }

  // coFloatOrPercent, the vector types and coString all accept free text: they
  // hold values like "50%", "0.42" or a comma-separated per-extruder list, none
  // of which a number input can represent.
  return (
    <input
      id={id}
      type="text"
      value={current}
      onChange={(e) => onChange(e.target.value)}
      disabled={disabled}
      className={inputClass}
    />
  );
}
