/**
 * A printer's depreciation, in its edit dialog (spec printer-depreciation).
 *
 * Not commissioned: the commissioning form, with a preview of what the printer starts with — the
 * residual in proportion to the life left, or the price actually paid. Commissioned: what is left
 * of the latest valuation at the printer's counter now, a revaluation, and the history, whose
 * latest entry alone can be deleted (the printer's hours stay). Every figure is the server's;
 * the preview alone is worked out here, the way the server will.
 */
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Trash2 } from 'lucide-react';

import { api, type PrinterDepreciation } from '../api/client';
import { NumberInput } from './NumberInput';
import { formatMoney } from '../utils/currency';
import { formatDateOnly } from '../utils/date';
import { useUiPreferences } from '../hooks/useUiPreferences';

const INPUT =
  'w-32 px-3 py-1.5 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:border-bambu-green focus:ring-1 focus:ring-bambu-green';
const BUTTON = 'px-3 py-1.5 rounded-lg text-sm bg-bambu-green text-white disabled:opacity-50';
const SECONDARY = 'px-3 py-1.5 rounded-lg text-sm border border-bambu-dark-tertiary text-bambu-gray';

/** Hours as the server rounds them: up to two decimals, no trailing zeros. */
function hours(value: number): string {
  return String(Math.round(value * 100) / 100);
}

function errorText(error: unknown): string | null {
  return error instanceof Error ? error.message : null;
}

export function PrinterDepreciationSection({ printerId, currency }: { printerId: number; currency: string }) {
  const { t } = useTranslation();
  const queryKey = ['printer-depreciation', printerId];
  const queryClient = useQueryClient();
  const { data, isError } = useQuery({ queryKey, queryFn: () => api.getPrinterDepreciation(printerId) });
  // A valuation changes no stamped print (a print's wear is stamped at its end), so the answer is all to refresh.
  const show = (answer: PrinterDepreciation) => queryClient.setQueryData(queryKey, answer);

  return (
    // The section sits inside the printer's edit form: Enter in its fields must not save (and close)
    // that form with the commissioning unsent.
    <div
      className="space-y-3 border-t border-bambu-dark-tertiary pt-4"
      onKeyDown={(event) => {
        if (event.key === 'Enter' && event.target instanceof HTMLInputElement) event.preventDefault();
      }}
    >
      <div>
        <h3 className="text-sm font-medium text-white">{t('printers.depreciation.title')}</h3>
        <p className="text-xs text-bambu-gray mt-1">{t('printers.depreciation.intro')}</p>
      </div>
      {isError && <p className="text-sm text-red-400">{t('printers.depreciation.loadFailed')}</p>}
      {data && data.standing == null && <CommissionForm printerId={printerId} data={data} currency={currency} onDone={show} />}
      {data && data.standing != null && (
        <Standing printerId={printerId} data={data} currency={currency} onDone={show} />
      )}
      {data && data.valuations.length > 0 && (
        <History printerId={printerId} data={data} currency={currency} onDone={show} />
      )}
    </div>
  );
}

type Props = {
  printerId: number;
  data: PrinterDepreciation;
  currency: string;
  onDone: (answer: PrinterDepreciation) => void;
};

function CommissionForm({ printerId, data, currency, onDone }: Props) {
  const { t } = useTranslation();
  const [newPrice, setNewPrice] = useState<number | null>(null);
  const [fullLife, setFullLife] = useState<number | null>(null);
  const [worked, setWorked] = useState<number | null>(null);
  const [paid, setPaid] = useState<number | null>(null);
  const [note, setNote] = useState('');
  const mutation = useMutation({
    mutationFn: () =>
      api.commissionPrinter(printerId, {
        new_price: newPrice ?? 0,
        full_life_hours: fullLife ?? 0,
        worked_hours: worked,
        paid_price: paid,
        note: note.trim() || null,
      }),
    onSuccess: onDone,
  });

  const workedNow = worked ?? data.printer_hours;
  const remaining = fullLife != null ? Math.max(0, fullLife - workedNow) : null;
  // As the server stores it: no life left is no value left, whatever was paid.
  let residual: number | null = null;
  if (remaining != null && remaining <= 0) residual = 0;
  else if (paid != null) residual = paid;
  else if (newPrice != null && fullLife != null && fullLife > 0 && remaining != null)
    residual = (newPrice * remaining) / fullLife;
  const ready = newPrice != null && newPrice > 0 && fullLife != null && fullLife > 0;

  return (
    <div className="space-y-2">
      <p className="text-xs text-bambu-gray">{t('printers.depreciation.notCommissioned')}</p>
      <div className="grid grid-cols-2 gap-2">
        <label className="text-xs text-bambu-gray" htmlFor={`dep-new-${printerId}`}>
          {t('printers.depreciation.newPrice')}
        </label>
        <NumberInput id={`dep-new-${printerId}`} allowEmpty min={0} step="any" value={newPrice} onChange={setNewPrice} className={INPUT} />
        <label className="text-xs text-bambu-gray" htmlFor={`dep-life-${printerId}`}>
          {t('printers.depreciation.fullLife')}
        </label>
        <NumberInput id={`dep-life-${printerId}`} allowEmpty min={0} step="any" value={fullLife} onChange={setFullLife} className={INPUT} />
        <label className="text-xs text-bambu-gray" htmlFor={`dep-worked-${printerId}`}>
          {t('printers.depreciation.worked')}
        </label>
        <NumberInput
          id={`dep-worked-${printerId}`}
          allowEmpty
          min={0}
          step="any"
          placeholder={hours(data.printer_hours)}
          value={worked}
          onChange={setWorked}
          className={INPUT}
        />
        <p className="col-span-2 text-xs text-bambu-gray/70">
          {t('printers.depreciation.workedHint', {
            hours: hours(data.printer_hours),
            counted: hours(data.runtime_hours),
          })}
        </p>
        <label className="text-xs text-bambu-gray" htmlFor={`dep-paid-${printerId}`}>
          {t('printers.depreciation.paid')}
        </label>
        <NumberInput id={`dep-paid-${printerId}`} allowEmpty min={0} step="any" value={paid} onChange={setPaid} className={INPUT} />
        <p className="col-span-2 text-xs text-bambu-gray/70">{t('printers.depreciation.paidHint')}</p>
        <label className="text-xs text-bambu-gray" htmlFor={`dep-note-${printerId}`}>
          {t('printers.depreciation.note')}
        </label>
        <input
          id={`dep-note-${printerId}`}
          maxLength={500}
          value={note}
          onChange={(e) => setNote(e.target.value)}
          className={INPUT}
        />
      </div>
      {ready && residual != null && remaining != null && (
        <p className="text-xs text-white" data-testid="commission-preview">
          {remaining > 0 && residual > 0
            ? t('printers.depreciation.preview', {
                residual: formatMoney(residual, currency),
                hours: hours(remaining),
                rate: formatMoney(residual / remaining, currency),
              })
            : t('printers.depreciation.previewSpent')}
        </p>
      )}
      {mutation.isError && (
        <p role="alert" className="text-sm text-red-400">
          {errorText(mutation.error)}
        </p>
      )}
      <button type="button" className={BUTTON} disabled={!ready || mutation.isPending} onClick={() => mutation.mutate()}>
        {t('printers.depreciation.commission')}
      </button>
    </div>
  );
}

function Standing({ printerId, data, currency, onDone }: Props) {
  const { t } = useTranslation();
  const standing = data.standing!;
  const latest = data.valuations.find((row) => row.id === standing.valuation_id);
  const [revaluing, setRevaluing] = useState(false);
  const [residual, setResidual] = useState<number | null>(null);
  const [remaining, setRemaining] = useState<number | null>(null);
  const [note, setNote] = useState('');
  const mutation = useMutation({
    mutationFn: () =>
      api.revaluePrinter(printerId, {
        residual_value: residual ?? 0,
        remaining_hours: remaining ?? 0,
        note: note.trim() || null,
      }),
    onSuccess: (answer) => {
      setRevaluing(false);
      onDone(answer);
    },
  });
  const percent =
    latest && latest.remaining_hours > 0
      ? Math.round((1 - standing.remaining_hours_now / latest.remaining_hours) * 100)
      : 100;

  const open = () => {
    setResidual(Math.round(standing.residual_now * 100) / 100);
    setRemaining(Math.round(standing.remaining_hours_now * 100) / 100);
    setNote('');
    setRevaluing(true);
  };

  return (
    <div className="space-y-2">
      <div data-testid="depreciation-standing" className="space-y-1">
        {standing.fully_depreciated ? (
          <p className="text-sm text-amber-300">{t('printers.depreciation.fullyDepreciated')}</p>
        ) : (
          <dl className="grid grid-cols-2 gap-x-3 gap-y-1 text-sm">
            <dt className="text-bambu-gray">{t('printers.depreciation.residualNow')}</dt>
            <dd className="text-white">{formatMoney(standing.residual_now, currency)}</dd>
            <dt className="text-bambu-gray">{t('printers.depreciation.rate')}</dt>
            <dd className="text-white">{formatMoney(standing.rate, currency)}</dd>
            <dt className="text-bambu-gray">{t('printers.depreciation.remaining')}</dt>
            <dd className="text-white">{t('printers.depreciation.hours', { hours: hours(standing.remaining_hours_now) })}</dd>
            <dd className="col-span-2 text-xs text-bambu-gray">{t('printers.depreciation.depreciated', { percent })}</dd>
          </dl>
        )}
      </div>
      {!revaluing && (
        <button type="button" className={SECONDARY} onClick={open}>
          {t('printers.depreciation.revalue')}
        </button>
      )}
      {revaluing && (
        <div className="space-y-2">
          <div className="grid grid-cols-2 gap-2">
            <label className="text-xs text-bambu-gray" htmlFor={`dep-residual-${printerId}`}>
              {t('printers.depreciation.residualValue')}
            </label>
            <NumberInput id={`dep-residual-${printerId}`} allowEmpty min={0} step="any" value={residual} onChange={setResidual} className={INPUT} />
            <label className="text-xs text-bambu-gray" htmlFor={`dep-remaining-${printerId}`}>
              {t('printers.depreciation.remainingHours')}
            </label>
            <NumberInput id={`dep-remaining-${printerId}`} allowEmpty min={0} step="any" value={remaining} onChange={setRemaining} className={INPUT} />
            <label className="text-xs text-bambu-gray" htmlFor={`dep-revalue-note-${printerId}`}>
              {t('printers.depreciation.note')}
            </label>
            <input
              id={`dep-revalue-note-${printerId}`}
              maxLength={500}
              value={note}
              onChange={(e) => setNote(e.target.value)}
              className={INPUT}
            />
          </div>
          {mutation.isError && (
            <p role="alert" className="text-sm text-red-400">
              {errorText(mutation.error)}
            </p>
          )}
          <div className="flex gap-2">
            <button
              type="button"
              className={BUTTON}
              disabled={residual == null || remaining == null || mutation.isPending}
              onClick={() => mutation.mutate()}
            >
              {t('printers.depreciation.saveValuation')}
            </button>
            <button type="button" className={SECONDARY} onClick={() => setRevaluing(false)}>
              {t('printers.depreciation.cancel')}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

function History({ printerId, data, currency, onDone }: Props) {
  const { t } = useTranslation();
  const { data: settings } = useUiPreferences();
  const dateFormat = settings?.date_format || 'system';
  const [confirming, setConfirming] = useState<number | null>(null);
  const mutation = useMutation({
    mutationFn: (valuationId: number) => api.deletePrinterValuation(printerId, valuationId),
    onSuccess: (answer) => {
      setConfirming(null);
      onDone(answer);
    },
  });

  return (
    <div className="space-y-1">
      <h4 className="text-xs font-medium text-bambu-gray">{t('printers.depreciation.history')}</h4>
      <ul className="space-y-1">
        {data.valuations.map((row) => (
          <li key={row.id} data-testid={`valuation-row-${row.id}`} className="text-xs text-bambu-gray">
            <div className="flex items-center gap-2">
              <span className="text-white">
                {row.kind === 'commission'
                  ? t('printers.depreciation.kindCommission')
                  : t('printers.depreciation.kindRevaluation')}
              </span>
              <span>{formatDateOnly(row.recorded_at, undefined, dateFormat)}</span>
              <span>{t('printers.depreciation.atHours', { hours: hours(row.hours_at) })}</span>
              <span>
                {t('printers.depreciation.rowValue', {
                  residual: formatMoney(row.residual_value, currency),
                  hours: hours(row.remaining_hours),
                })}
              </span>
              {row.created_by_name && <span>{row.created_by_name}</span>}
              {row.deletable && confirming !== row.id && (
                <button
                  type="button"
                  aria-label={t('printers.depreciation.deleteValuation')}
                  data-hint={t('printers.depreciation.deleteValuation')}
                  className="ml-auto text-bambu-gray hover:text-red-400"
                  onClick={() => setConfirming(row.id)}
                >
                  <Trash2 className="w-3.5 h-3.5" />
                </button>
              )}
            </div>
            {row.note && <p className="text-bambu-gray/80">{row.note}</p>}
            {confirming === row.id && (
              <div className="flex items-center gap-2 mt-1">
                <span className="text-amber-300">
                  {row.kind === 'commission'
                    ? t('printers.depreciation.confirmDeleteCommission')
                    : t('printers.depreciation.confirmDelete')}
                </span>
                <button
                  type="button"
                  className="px-2 py-1 rounded bg-red-600 text-white"
                  disabled={mutation.isPending}
                  onClick={() => mutation.mutate(row.id)}
                >
                  {t('printers.depreciation.delete')}
                </button>
                <button type="button" className={SECONDARY} onClick={() => setConfirming(null)}>
                  {t('printers.depreciation.cancel')}
                </button>
              </div>
            )}
            {confirming === row.id && mutation.isError && (
              <p role="alert" className="text-red-400">
                {errorText(mutation.error)}
              </p>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}
