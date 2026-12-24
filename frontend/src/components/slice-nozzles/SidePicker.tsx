import { AlertTriangle } from 'lucide-react';
import { useId } from 'react';
import { useTranslation } from 'react-i18next';

import type { SlicePlanPreview } from '../../api/client';
import { Select } from '../Select';
import { flowLabel } from './flowLabel';
import type { FilamentSide } from './nozzleRequest';

type PlannedFilament = SlicePlanPreview['filaments'][number];

/**
 * The side the plan put an H2C's one printed filament on, and why (upstream #4074). Nothing is
 * picked there: a side by hand is only for a two-extruder profile without a rack.
 */
export function PlannedSide({ planned }: { planned?: PlannedFilament }) {
  const { t } = useTranslation();
  if (!planned?.side || !planned.reason || planned.reason === 'person') return null;
  return (
    <p className="text-xs text-bambu-gray/70">
      {t('slice.nozzles.plannedSide', {
        side: planned.side === 1 ? t('slice.nozzles.sideLeft') : t('slice.nozzles.sideRight'),
        reason: t(`slice.nozzles.reason.${planned.reason}`),
      })}
    </p>
  );
}

/**
 * The hotend of an H3C or P3C a filament is cut for (upstream #3987): the one its spool feeds,
 * or, with no such spool on the rack sent, only the flow it is cut for.
 */
export function PlannedHotend({ planned }: { planned?: PlannedFilament }) {
  const { t } = useTranslation();
  if (!planned?.hotend || !planned.hotend_flow) return null;
  const flow = flowLabel(t, planned.hotend_flow);
  return (
    <p className="text-xs text-bambu-gray/70">
      {planned.reason === 'spool'
        ? t('slice.nozzles.plannedHotend', { hotend: planned.hotend, flow, reason: t('slice.nozzles.reason.spool') })
        : t('slice.nozzles.plannedHotendNoSpool', { flow })}
    </p>
  );
}

/**
 * One filament's side on a two-extruder profile without a rack (G01·П1 §11): Auto, or the
 * slicer extruder on the printer's left or right. Auto says the side the plan chose and why; a
 * side the person picked that the plan found closed is warned about.
 */
export function SidePicker({
  filament,
  options,
  value,
  onChange,
  planned,
  closed,
  disabled,
}: {
  /** The filament row's own label, for the picker's name. */
  filament: string;
  options: { extruder: 1 | 2; side: 'left' | 'right' }[];
  value: FilamentSide;
  onChange: (side: FilamentSide) => void;
  planned?: PlannedFilament;
  closed: boolean;
  disabled?: boolean;
}) {
  const { t } = useTranslation();
  const selectId = useId();
  const sideName = (side: 'left' | 'right') => (side === 'left' ? t('slice.nozzles.sideLeft') : t('slice.nozzles.sideRight'));
  const plannedSide = value === 0 ? options.find((o) => o.extruder === planned?.side) : undefined;
  const auto = !plannedSide
    ? t('slice.nozzles.auto')
    : planned?.reason && planned.reason !== 'person'
      ? t('slice.nozzles.autoSideReason', {
          side: sideName(plannedSide.side),
          reason: t(`slice.nozzles.reason.${planned.reason}`),
        })
      : t('slice.nozzles.autoSide', { side: sideName(plannedSide.side) });
  const ordered = [...options].sort((a, b) => (a.side === b.side ? 0 : a.side === 'left' ? -1 : 1));
  return (
    <div className="block">
      <label htmlFor={selectId} className="flex items-center gap-2 text-xs text-bambu-gray mb-1">
        <span>{t('slice.nozzles.side')}</span>
      </label>
      <Select
        id={selectId}
        className="w-full min-w-0"
        aria-label={t('slice.nozzles.sideFor', { filament })}
        value={String(value)}
        onChange={(e) => onChange(Number(e.target.value) as FilamentSide)}
        disabled={disabled}
      >
        <option value="0">{auto}</option>
        {ordered.map((o) => (
          <option key={o.extruder} value={String(o.extruder)}>
            {sideName(o.side)}
          </option>
        ))}
      </Select>
      {closed && (
        <p
          role="status"
          className="mt-1 flex items-start gap-2 text-xs rounded-md border p-2 border-amber-300 dark:border-amber-700/40 bg-amber-50 dark:bg-amber-900/20 text-amber-800 dark:text-amber-200"
        >
          <AlertTriangle className="w-3.5 h-3.5 mt-0.5 flex-shrink-0" aria-hidden="true" />
          <span className="min-w-0 break-words">{t('slice.nozzles.closedSide')}</span>
        </p>
      )}
    </div>
  );
}
