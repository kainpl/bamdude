import { useId, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { AlertTriangle, ChevronDown } from 'lucide-react';
import { api, type Printer } from '../../api/client';
import { NumberInput } from '../NumberInput';
import { inheritedLoad, loadRows, loadWarnings, loadsUneven, MAX_LOAD, setModelLoad, type StaggerLoadSettings } from './staggerLoadRules';

interface Props {
  /** The farm's printers that are not archived. */
  printers: Printer[];
  settings: StaggerLoadSettings;
  onChange: (key: 'stagger_model_loads' | 'stagger_default_load', value: string | number) => void;
}

const FIELD = 'w-24 px-2 py-1 bg-bambu-dark border rounded text-white text-sm text-center focus:border-bambu-green focus:outline-none';

/**
 * How much each printer model adds to its staggered-start groups. Closed until somebody needs it: with
 * nothing entered every printer weighs 1 and the limit counts printers. The warnings stay outside the
 * fold, because the commonest slip is a limit left behind once the loads are gone.
 */
export function StaggerLoads({ printers, settings, onChange }: Props) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const panel = useId();
  const byTags = !!settings.stagger_split_by_tags;
  const byLocation = !!settings.stagger_split_by_location;
  // The queries of the group pickers above, so nothing is asked twice.
  const tags = useQuery({ queryKey: ['printer-tags'], queryFn: api.getPrinterTags, enabled: byTags });
  const places = useQuery({ queryKey: ['printer-locations'], queryFn: api.getPrinterLocations, enabled: byLocation });

  const defaultLoad = settings.stagger_default_load ?? 1;
  const limit = settings.stagger_concurrent ?? 2;
  const rows = loadRows(printers, settings.stagger_model_loads, defaultLoad);
  // An unreadable load holds the whole group.
  const atOnce = (load: number | null) => (load === null ? 1 : Math.max(1, Math.floor(limit / load)));
  const defaultUnreadable = inheritedLoad(null, '{}', defaultLoad) === null;
  const unreadable = defaultUnreadable || rows.some((row) => row.load === null);
  const own = printers.filter((printer) => printer.stagger_load != null);
  const groupsKnown = (!byTags || !!tags.data) && (!byLocation || !!places.data);
  const warnings = groupsKnown ? loadWarnings(printers, settings, tags.data?.tags ?? [], places.data?.locations ?? []) : [];

  return (
    <div className="space-y-2 pt-3 border-t border-bambu-dark-tertiary" data-testid="stagger-loads">
      <button type="button" aria-expanded={open} aria-controls={panel} onClick={() => setOpen(!open)}
        className="w-full flex items-center justify-between gap-3 text-left">
        <span className="text-sm text-white">{t('settings.staggerLoads.title')}</span>
        <ChevronDown className={`w-4 h-4 shrink-0 text-bambu-gray transition-transform ${open ? 'rotate-180' : ''}`} aria-hidden />
      </button>
      <p className="text-xs text-bambu-gray">
        {t(loadsUneven(printers, settings.stagger_model_loads, defaultLoad) ? 'settings.staggerLoads.uneven' : 'settings.staggerLoads.even')}
      </p>
      {unreadable && <p className="text-xs text-red-600 dark:text-red-400">{t('settings.staggerLoads.unreadable')}</p>}
      {open && (
        <div id={panel} className="space-y-3">
          <p className="text-xs text-bambu-gray">{t('settings.staggerLoads.help')}</p>
          <table className="w-full text-sm text-white">
            <thead>
              <tr className="text-xs text-bambu-gray text-left">
                <th className="font-normal py-1">{t('settings.staggerLoads.model')}</th>
                <th className="font-normal py-1 px-2 text-right">{t('settings.staggerLoads.printers')}</th>
                <th className="font-normal py-1 px-2 text-center">{t('settings.staggerLoads.load')}</th>
                <th className="font-normal py-1 text-right">{t('settings.staggerLoads.atOnce', { limit })}</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.key}>
                  <td className="py-1">{row.model}</td>
                  <td className="py-1 px-2 text-right tabular-nums">{row.printers}</td>
                  <td className="py-1 px-2 text-center">
                    <NumberInput allowEmpty integer min={1} max={MAX_LOAD} value={row.own} placeholder={String(defaultLoad)}
                      aria-label={t('settings.staggerLoads.loadOf', { name: row.model })} aria-invalid={row.load === null}
                      onChange={(value) => onChange('stagger_model_loads', setModelLoad(settings.stagger_model_loads, row.model, value))}
                      className={`${FIELD} ${row.load === null ? 'border-red-500' : 'border-bambu-dark-tertiary'}`} />
                  </td>
                  <td className="py-1 text-right tabular-nums">{atOnce(row.load)}</td>
                </tr>
              ))}
              <tr>
                <td className="py-1" colSpan={2}>{t('settings.staggerLoads.default')}</td>
                <td className="py-1 px-2 text-center">
                  <NumberInput integer min={1} max={MAX_LOAD} fallback={1} value={defaultLoad} aria-label={t('settings.staggerLoads.default')} aria-invalid={defaultUnreadable}
                    onChange={(value) => onChange('stagger_default_load', value)} className={`${FIELD} ${defaultUnreadable ? 'border-red-500' : 'border-bambu-dark-tertiary'}`} />
                </td>
                <td className="py-1 text-right tabular-nums">{atOnce(defaultUnreadable ? null : defaultLoad)}</td>
              </tr>
            </tbody>
          </table>
          {own.length > 0 && (
            <p className="text-xs text-bambu-gray">
              {t('settings.staggerLoads.own', { list: own.map((printer) => `${printer.name} – ${printer.stagger_load}`).join(', ') })}
            </p>
          )}
        </div>
      )}
      {warnings.map((warning) => (
        <p key={`${warning.kind}:${warning.group}:${warning.kind === 'heavier' ? warning.who : ''}`}
          className="flex items-start gap-1.5 text-xs text-amber-700 dark:text-amber-400">
          <AlertTriangle className="w-3.5 h-3.5 mt-px shrink-0" aria-hidden />
          <span>{t(`settings.staggerLoads.${warning.kind}${warning.group === null ? '' : 'Group'}`, { ...warning })}</span>
        </p>
      ))}
    </div>
  );
}
