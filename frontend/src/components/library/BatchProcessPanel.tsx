import { useTranslation } from 'react-i18next';
import { useState } from 'react';
import { useSlicerSettingLabels } from '../../hooks/useSlicerSettingLabels';
import { BATCH_CHOICES, BATCH_NUMERIC_BOUNDS, BATCH_PORTABLE } from './assembleForm';
import { Select } from '../Select';
import { useSlicerProcessData } from '../../lib/slicerProcessData';
import type { ProcessOption } from '../../types/slicerSettings';
import type { AssemblyProcessOverrides } from '../../api/client';
import type { SlicerKind } from '../../hooks/useSlicerHealth';

const GROUPS = [
  ['layer', ['layer_height']],
  ['strength', ['wall_loops', 'top_shell_layers', 'bottom_shell_layers', 'top_shell_thickness', 'bottom_shell_thickness', 'sparse_infill_pattern', 'sparse_infill_density']],
  ['adhesion', ['brim_type', 'brim_width']],
  ['supports', ['enable_support', 'support_type', 'support_on_build_plate_only', 'support_threshold_angle']],
  ['advanced', ['top_surface_pattern', 'bottom_surface_pattern', 'seam_position']],
] as const;

/**
 * What a batch field offers on this slicer: the slicer's own choices, in their
 * portable names, that the server takes. A choice the slicer labels "Painted"
 * needs painting on a model, which an assembly has none of – Bambu Studio's
 * `brim_ears` is one, unlike OrcaSlicer's automatic mouse ears.
 */
function offeredChoices(slicer: SlicerKind, key: keyof AssemblyProcessOverrides, option: ProcessOption) {
  const allowed = BATCH_CHOICES[key];
  if (!option.enum_values || !allowed) return null;
  const portable = BATCH_PORTABLE[slicer][key] ?? {};
  return option.enum_values
    .map((value, i) => ({ value: portable[value] ?? value, label: option.enum_labels?.[i] ?? value }))
    .filter((choice) => choice.label !== 'Painted' && allowed.includes(choice.value));
}

/**
 * The common process settings of one assembly, in the options, labels and
 * choices of the slicer it slices with; what is sent keeps the portable names
 * the server takes.
 */
export function BatchProcessPanel({
  values,
  onChange,
  slicer,
}: {
  values: AssemblyProcessOverrides;
  onChange: (v: AssemblyProcessOverrides) => void;
  /** The slicer the assembly slices with; `null` while it is not known. */
  slicer: SlicerKind | null;
}) {
  const { t } = useTranslation();
  const [expanded, setExpanded] = useState(false);
  const { data, failed } = useSlicerProcessData(expanded ? slicer : null);
  const schema = data?.schema ?? null;
  const tr = useSlicerSettingLabels(expanded, slicer);

  function set<K extends keyof AssemblyProcessOverrides>(key: K, value: AssemblyProcessOverrides[K]) {
    const next = { ...values };
    if (value === undefined) delete next[key];
    else next[key] = value;
    onChange(next);
  }

  const field = (key: keyof AssemblyProcessOverrides) => {
    if (!schema || slicer === null) return null;
    const option = schema[key];
    if (!option) return null;
    const enabled = Object.hasOwn(values, key);
    const bounds = BATCH_NUMERIC_BOUNDS[key];
    const choices = offeredChoices(slicer, key, option);
    const portableDefault = (BATCH_PORTABLE[slicer][key] ?? {})[String(option.default)] ?? option.default;
    const defaultValue = bounds
      ? Number(String(option.default).replace('%', ''))
      : choices && !choices.some((c) => c.value === portableDefault)
        ? choices[0]?.value
        : portableDefault;
    // A value set under the other slicer, or saved with the project, that this
    // slicer does not offer: shown as it is and named, never swapped silently.
    const notOffered = enabled && choices !== null && !choices.some((c) => c.value === String(values[key]));
    const label = tr(option.label);
    return <div key={key} className="space-y-1">
      <label className="flex items-center gap-2 text-sm text-white" data-hint={label}>
        <input type="checkbox" checked={enabled} aria-label={label} onChange={(e) => set(key, e.target.checked ? defaultValue as string | number | boolean : undefined)} />
        {label}{option.sidetext ? ` (${tr(option.sidetext)})` : ''}
      </label>
      {!enabled ? <p className="text-xs text-bambu-gray ml-6">{t('batchProcess.fromProfile')}</p> : choices ?
        <>
          <Select tone="raised" aria-label={`${label}: ${t('batchProcess.value')}`} className="w-full" value={String(values[key])} onChange={(e) => set(key, e.target.value)}>
            {notOffered && <option value={String(values[key])}>{String(values[key])}</option>}
            {choices.map((c) => <option key={c.value} value={c.value}>{tr(c.label)}</option>)}
          </Select>
          {notOffered && <p className="text-xs text-amber-400">{t('batchProcess.notOffered')}</p>}
        </> : option.type === 'coBool' ?
        <Select tone="raised" aria-label={`${label}: ${t('batchProcess.value')}`} className="w-full" value={String(values[key])} onChange={(e) => set(key, e.target.value === 'true')}>
          <option value="true">{t('batchProcess.on')}</option><option value="false">{t('batchProcess.off')}</option>
        </Select> : <input aria-label={`${label}: ${t('batchProcess.value')}`} type="number" required min={bounds?.[0]} max={bounds?.[1]} step={bounds?.[2] ? 1 : 0.01} className="w-full rounded bg-bambu-dark-secondary border border-bambu-dark-tertiary p-2" defaultValue={Number.isFinite(values[key]) ? String(values[key]) : ''} onChange={(e) => set(key, e.target.valueAsNumber)} />}
    </div>;
  };
  return <section className="rounded-lg border border-bambu-green/50 bg-bambu-green/5 p-3 space-y-3" data-testid="batch-process-panel">
    <div className="flex flex-wrap justify-between items-center gap-2"><div><h3 className="font-medium text-white">{t('batchProcess.title')}</h3><span className="text-xs text-bambu-gray">{t('batchProcess.count', { count: Object.keys(values).length })}</span></div>
      <button type="button" aria-expanded={expanded} className="rounded bg-bambu-green px-3 py-2 text-sm font-medium text-white" onClick={() => setExpanded(!expanded)}>{t(expanded ? 'batchProcess.collapse' : 'batchProcess.configure')}</button></div>
    <p className="text-xs text-bambu-gray">{t('batchProcess.hint')}</p>
    {expanded && !schema && <p className="text-sm text-bambu-gray">{t(failed ? 'batchProcess.loadFailed' : 'common.loading')}</p>}
    {expanded && schema && <><button type="button" className="text-sm text-bambu-green" onClick={() => onChange({})}>{t('batchProcess.reset')}</button>
    {GROUPS.map(([group, keys]) => group === 'advanced' ? <details key={group}><summary className="cursor-pointer text-sm text-white">{t(`batchProcess.${group}`)}</summary><div className="grid grid-cols-1 sm:grid-cols-2 gap-3 mt-2">{keys.map(field)}</div></details> :
      <fieldset key={group}><legend className="text-sm font-medium text-white mb-2">{t(`batchProcess.${group}`)}</legend><div className="grid grid-cols-1 sm:grid-cols-2 gap-3">{keys.map(field)}</div></fieldset>)}
    <p className="text-xs text-amber-400">{t('batchProcess.footprint')}</p></>}
  </section>;
}
