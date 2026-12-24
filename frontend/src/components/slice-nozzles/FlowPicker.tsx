import { useId } from 'react';
import { useTranslation } from 'react-i18next';

import type { NozzleFlowName, SlicePlanPreview, SliceProfileExtruder } from '../../api/client';
import { Select } from '../Select';
import { flowsOffered } from './nozzleRequest';

type TFunction = ReturnType<typeof useTranslation>['t'];
type PlannedExtruder = SlicePlanPreview['extruders'][number];

const CLASS_KEYS: Record<string, string> = {
  Standard: 'standard',
  'High Flow': 'highFlow',
  'TPU High Flow': 'tpuHighFlow',
  TPU285: 'tpu285',
  'E3D High Flow': 'e3dHighFlow',
};

/** A flow class's name as the dialog says it; a name it does not know is said as it came. */
function flowLabel(t: TFunction, name: string): string {
  const key = CLASS_KEYS[name];
  return key ? t(`slice.nozzles.class.${key}`) : name;
}

/** What the plan puts on one extruder and where that came from, as the server answered it. */
function plannedText(t: TFunction, planned: PlannedExtruder): string {
  const printer = planned.printer_name ?? '';
  const source =
    planned.source === 'printer'
      ? t('slice.nozzles.source.printer', { printer })
      : planned.source === 'rack'
        ? t('slice.nozzles.source.rack', { printer })
        : planned.source === 'unread'
          ? t('slice.nozzles.source.unread', { printer })
          : planned.source === 'standard' && printer
            ? t('slice.nozzles.source.standardForPrinter', { printer })
            : t(`slice.nozzles.source.${planned.source}`);
  return planned.flow ? t('slice.nozzles.planned', { flow: flowLabel(t, planned.flow), source }) : source;
}

function extruderLabel(t: TFunction, side: SliceProfileExtruder['side']): string {
  if (side === 'left') return t('slice.nozzles.flowLeft');
  if (side === 'right') return t('slice.nozzles.flowRight');
  if (side === 'rack') return t('slice.nozzles.flowRack');
  return t('slice.nozzles.flow');
}

function FlowRow({
  extruder,
  offered,
  value,
  onPick,
  planned,
  disabled,
}: {
  extruder: SliceProfileExtruder;
  offered: NozzleFlowName[];
  value: NozzleFlowName | null;
  onPick: (name: NozzleFlowName | null) => void;
  planned: PlannedExtruder | undefined;
  disabled?: boolean;
}) {
  const { t } = useTranslation();
  const selectId = useId();
  const label = extruderLabel(t, extruder.side);
  return (
    <div className="block">
      <label htmlFor={selectId} className="flex items-center gap-2 text-xs text-bambu-gray mb-1">
        <span>{label}</span>
      </label>
      {offered.length > 1 ? (
        <Select
          id={selectId}
          className="w-full min-w-0"
          value={value ?? ''}
          onChange={(e) => onPick((e.target.value || null) as NozzleFlowName | null)}
          disabled={disabled}
        >
          <option value="">{t('slice.nozzles.auto')}</option>
          {offered.map((name) => (
            <option key={name} value={name}>
              {flowLabel(t, name)}
            </option>
          ))}
        </Select>
      ) : null}
      {planned && <p className="mt-1 text-xs text-bambu-gray/70">{plannedText(t, planned)}</p>}
    </div>
  );
}

/**
 * A flow class per slicer extruder (G01·П1 §11): a pick only where the profile has more than one
 * variant the sidecar takes, and beside it what the plan puts there. «Auto» is no name – the plan
 * fills it by its own rules, which only the server has.
 */
export function FlowPicker({
  extruders,
  sidecarVersion,
  value,
  onChange,
  planned,
  disabled,
}: {
  extruders: SliceProfileExtruder[];
  sidecarVersion: number | null | undefined;
  /** One per extruder: the class a person picked, null for Auto. */
  value: (NozzleFlowName | null)[];
  onChange: (next: (NozzleFlowName | null)[]) => void;
  planned?: PlannedExtruder[];
  disabled?: boolean;
}) {
  const rows = extruders
    .map((extruder, i) => ({
      extruder,
      i,
      offered: flowsOffered(extruder.classes, sidecarVersion),
      plan: planned?.find((p) => p.extruder === extruder.extruder),
    }))
    .filter((row) => row.offered.length > 1 || row.plan);
  if (rows.length === 0) return null;
  return (
    <div className="space-y-2">
      {rows.map(({ extruder, i, offered, plan }) => (
        <FlowRow
          key={extruder.extruder}
          extruder={extruder}
          offered={offered}
          value={value[i] ?? null}
          onPick={(name) => onChange(extruders.map((_, j) => (j === i ? name : (value[j] ?? null))))}
          planned={plan}
          disabled={disabled}
        />
      ))}
    </div>
  );
}
