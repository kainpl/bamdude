import { useTranslation } from 'react-i18next';
import { useEffect, useState } from 'react';
import { useSlicerSettingLabels } from '../../hooks/useSlicerSettingLabels';
import { BATCH_NUMERIC_BOUNDS } from './assembleForm';
import { Select } from '../Select';
import type { ProcessSchema } from '../../types/slicerSettings';
import type { AssemblyProcessOverrides } from '../../api/client';

const GROUPS = [
  ['layer', ['layer_height']],
  ['strength', ['wall_loops', 'top_shell_layers', 'bottom_shell_layers', 'top_shell_thickness', 'bottom_shell_thickness', 'sparse_infill_pattern', 'sparse_infill_density']],
  ['adhesion', ['brim_type', 'brim_width']],
  ['supports', ['enable_support', 'support_type', 'support_on_build_plate_only', 'support_threshold_angle']],
  ['advanced', ['top_surface_pattern', 'bottom_surface_pattern', 'seam_position']],
] as const;


export function BatchProcessPanel({ values, onChange }: { values: AssemblyProcessOverrides; onChange: (v: AssemblyProcessOverrides) => void }) {
  const { t } = useTranslation();
  const [expanded, setExpanded] = useState(false);
  const [schema, setSchema] = useState<ProcessSchema | null>(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const tr = useSlicerSettingLabels(expanded);
  useEffect(() => {
    if (!expanded || schema) return;
    let cancelled = false;
    import('../../data/slicer/process-schema.json').then(({ default: options }) => {
      if (!cancelled) setSchema(options as unknown as ProcessSchema);
    }).catch(() => {
      if (!cancelled) setLoadFailed(true);
    });
    return () => { cancelled = true; };
  }, [expanded, schema]);

  function set<K extends keyof AssemblyProcessOverrides>(key: K, value: AssemblyProcessOverrides[K]) {
    const next = { ...values };
    if (value === undefined) delete next[key];
    else next[key] = value;
    onChange(next);
  }

  const field = (key: keyof AssemblyProcessOverrides) => {
    if (!schema) return null;
    const option = schema[key];
    const enabled = Object.hasOwn(values, key);
    const bounds = BATCH_NUMERIC_BOUNDS[key];
    const enums = option.enum_values?.filter((v) => v !== 'painted' && !v.endsWith('(manual)'));
    const defaultValue = bounds ? Number(String(option.default).replace('%', '')) : option.default;
    const label = tr(option.label);
    return <div key={key} className="space-y-1">
      <label className="flex items-center gap-2 text-sm text-white" data-hint={label}>
        <input type="checkbox" checked={enabled} aria-label={label} onChange={(e) => set(key, e.target.checked ? defaultValue as string | number | boolean : undefined)} />
        {label}{option.sidetext ? ` (${tr(option.sidetext)})` : ''}
      </label>
      {!enabled ? <p className="text-xs text-bambu-gray ml-6">{t('batchProcess.fromProfile')}</p> : enums ?
        <Select tone="raised" aria-label={`${label}: ${t('batchProcess.value')}`} className="w-full" value={String(values[key])} onChange={(e) => set(key, e.target.value)}>
          {enums.map((v) => <option key={v} value={v}>{tr(option.enum_labels?.[option.enum_values!.indexOf(v)] ?? v)}</option>)}
        </Select> : option.type === 'coBool' ?
        <Select tone="raised" aria-label={`${label}: ${t('batchProcess.value')}`} className="w-full" value={String(values[key])} onChange={(e) => set(key, e.target.value === 'true')}>
          <option value="true">{t('batchProcess.on')}</option><option value="false">{t('batchProcess.off')}</option>
        </Select> : <input aria-label={`${label}: ${t('batchProcess.value')}`} type="number" required min={bounds?.[0]} max={bounds?.[1]} step={bounds?.[2] ? 1 : 0.01} className="w-full rounded bg-bambu-dark-secondary border border-bambu-dark-tertiary p-2" defaultValue={Number.isFinite(values[key]) ? String(values[key]) : ''} onChange={(e) => set(key, e.target.valueAsNumber)} />}
    </div>;
  };
  return <section className="rounded-lg border border-bambu-green/50 bg-bambu-green/5 p-3 space-y-3" data-testid="batch-process-panel">
    <div className="flex flex-wrap justify-between items-center gap-2"><div><h3 className="font-medium text-white">{t('batchProcess.title')}</h3><span className="text-xs text-bambu-gray">{t('batchProcess.count', { count: Object.keys(values).length })}</span></div>
      <button type="button" aria-expanded={expanded} className="rounded bg-bambu-green px-3 py-2 text-sm font-medium text-white" onClick={() => { setLoadFailed(false); setExpanded(!expanded); }}>{t(expanded ? 'batchProcess.collapse' : 'batchProcess.configure')}</button></div>
    <p className="text-xs text-bambu-gray">{t('batchProcess.hint')}</p>
    {expanded && !schema && <p className="text-sm text-bambu-gray">{t(loadFailed ? 'batchProcess.loadFailed' : 'common.loading')}</p>}
    {expanded && schema && <><button type="button" className="text-sm text-bambu-green" onClick={() => onChange({})}>{t('batchProcess.reset')}</button>
    {GROUPS.map(([group, keys]) => group === 'advanced' ? <details key={group}><summary className="cursor-pointer text-sm text-white">{t(`batchProcess.${group}`)}</summary><div className="grid grid-cols-1 sm:grid-cols-2 gap-3 mt-2">{keys.map(field)}</div></details> :
      <fieldset key={group}><legend className="text-sm font-medium text-white mb-2">{t(`batchProcess.${group}`)}</legend><div className="grid grid-cols-1 sm:grid-cols-2 gap-3">{keys.map(field)}</div></fieldset>)}
    <p className="text-xs text-amber-400">{t('batchProcess.footprint')}</p></>}
  </section>;
}
