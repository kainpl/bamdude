/**
 * Where a part taken off a printer goes — chosen by the person, never assumed: back to the stock
 * as used (with its shelf place), onto another printer (which, and where on it), or retired. No
 * option starts chosen. The reason is the caller's field: a removal always says why, a replaced
 * part only when it is retired. A retired part's remainder goes to its carrier unless the person
 * writes it off as a loss — for a part that failed through no customer's doing.
 */
import { comparePrinterNames } from '../../utils/printerLabel';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api, type SparePartDestination } from '../../api/client';
import type { DestinationDraft } from './destination';
import { Select } from '../Select';
import { DOWNTIME_FIELD } from '../downtime/causes';

export function DestinationFields({
  idPrefix,
  value,
  onChange,
  fromPrinterId,
  disabled,
}: {
  idPrefix: string;
  value: DestinationDraft;
  onChange: (next: DestinationDraft) => void;
  /** The printer the part comes off — not offered as «another printer». */
  fromPrinterId: number | null;
  disabled?: boolean;
}) {
  const { t } = useTranslation();
  const { data: printers } = useQuery({ queryKey: ['printers'], queryFn: api.getPrinters, enabled: value.kind === 'printer' });
  const others = [...(printers ?? [])].filter((printer) => printer.id !== fromPrinterId).sort((a, b) => comparePrinterNames(a.name, b.name));
  const set = (patch: Partial<DestinationDraft>) => onChange({ ...value, ...patch });
  const kinds: SparePartDestination['kind'][] = ['stock', 'printer', 'retired'];

  return (
    <fieldset className="space-y-2" disabled={disabled}>
      <legend className="block text-xs text-bambu-gray">{t('spareParts.destination.title')}</legend>
      <div className="flex flex-wrap gap-x-4 gap-y-1">
        {kinds.map((kind) => (
          <label key={kind} className="flex items-center gap-2 text-sm text-white">
            <input
              type="radio"
              name={`${idPrefix}-destination`}
              className="accent-bambu-green"
              checked={value.kind === kind}
              onChange={() => set({ kind })}
            />
            {t(`spareParts.destination.${kind}`)}
          </label>
        ))}
      </div>
      {value.kind === 'stock' && (
        <div className="space-y-1">
          <label htmlFor={`${idPrefix}-shelf`} className="block text-xs text-bambu-gray">{t('spareParts.destination.shelf')}</label>
          <input
            id={`${idPrefix}-shelf`}
            type="text"
            maxLength={64}
            value={value.shelf}
            onChange={(e) => set({ shelf: e.target.value })}
            className={DOWNTIME_FIELD}
          />
        </div>
      )}
      {value.kind === 'retired' && (
        <div className="space-y-0.5">
          <label className="flex items-start gap-2 text-sm text-white">
            <input
              type="checkbox"
              className="mt-0.5 accent-bambu-green"
              checked={value.asLoss}
              aria-describedby={`${idPrefix}-as-loss-hint`}
              onChange={(e) => set({ asLoss: e.target.checked })}
            />
            {t('spareParts.destination.asLoss')}
          </label>
          <p id={`${idPrefix}-as-loss-hint`} className="pl-6 text-xs text-bambu-gray">
            {t('spareParts.destination.asLossHint')}
          </p>
        </div>
      )}
      {value.kind === 'printer' && (
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
          <div className="space-y-1">
            <label htmlFor={`${idPrefix}-printer`} className="block text-xs text-bambu-gray">{t('spareParts.destination.printerField')}</label>
            <Select id={`${idPrefix}-printer`} value={value.printerId} onChange={(e) => set({ printerId: e.target.value })}>
              <option value="">{t('spareParts.destination.choosePrinterOption')}</option>
              {others.map((printer) => (
                <option key={printer.id} value={printer.id}>{printer.name}</option>
              ))}
            </Select>
          </div>
          <div className="space-y-1">
            <label htmlFor={`${idPrefix}-place`} className="block text-xs text-bambu-gray">{t('spareParts.destination.place')}</label>
            <input
              id={`${idPrefix}-place`}
              type="text"
              maxLength={120}
              value={value.place}
              onChange={(e) => set({ place: e.target.value })}
              className={DOWNTIME_FIELD}
            />
          </div>
        </div>
      )}
    </fieldset>
  );
}
