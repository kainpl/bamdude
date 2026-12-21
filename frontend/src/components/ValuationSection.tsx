/**
 * A valuation: a printer's in its edit dialog (spec printer-depreciation), an accessory's or a
 * part's on its item page (spec equipment-wear §4) — one form, in the subject's own basis.
 *
 * Not commissioned: the commissioning form, with a preview of what the subject starts with — the
 * residual in proportion to the life left, or the price actually paid. Commissioned: what is left
 * of the latest valuation at the subject's counter now, a revaluation, and the history, whose
 * latest entry alone can be deleted (the counter stays). A part whose price went to what it was
 * installed on says so and takes no valuation; one whose price waits on a carrier may let that
 * price go as it is commissioned. Every figure is the server's; the preview alone is worked out
 * here, the way the server will.
 */
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Trash2 } from 'lucide-react';

import { api, type InstanceValuation, type PrinterDepreciation, type WearBasis } from '../api/client';
import { NumberInput } from './NumberInput';
import { formatMoney } from '../utils/currency';
import { formatDateOnly } from '../utils/date';
import { useUiPreferences } from '../hooks/useUiPreferences';

const INPUT =
  'w-32 px-3 py-1.5 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:border-bambu-green focus:ring-1 focus:ring-bambu-green';
const BUTTON = 'px-3 py-1.5 rounded-lg text-sm bg-bambu-green text-white disabled:opacity-50';
const SECONDARY = 'px-3 py-1.5 rounded-lg text-sm border border-bambu-dark-tertiary text-bambu-gray';

export type ValuationSubject = { kind: 'printer'; id: number } | { kind: 'instance'; id: number };

/** Units as the server rounds them: up to two decimals, no trailing zeros. */
function units(value: number): string {
  return String(Math.round(value * 100) / 100);
}

function errorText(error: unknown): string | null {
  return error instanceof Error ? error.message : null;
}

/** One record of the history, whichever subject it belongs to. */
interface Row {
  id: number;
  kind: 'commission' | 'revaluation' | 'addition' | 'removal';
  recorded_at: string;
  at: number;
  residual_value: number;
  remaining: number;
  amount: number | null;
  note: string | null;
  created_by_name: string | null;
  deletable: boolean;
}

/** A printer's and an instance's answer, read the same way. */
interface Model {
  basis: WearBasis | null;
  /** The counter now, in `basis`. */
  usage: number;
  /** A printer's own count: the floor for the hours already worked. */
  counted: number | null;
  standing: { valuation_id: number; rate: number; residual_now: number; remaining_now: number; fully_depreciated: boolean } | null;
  rows: Row[];
  priceToCarrier: boolean;
  pendingAmount: number | null;
}

function printerModel(data: PrinterDepreciation): Model {
  return {
    basis: 'hours',
    usage: data.printer_hours,
    counted: data.runtime_hours,
    standing: data.standing && {
      valuation_id: data.standing.valuation_id,
      rate: data.standing.rate,
      residual_now: data.standing.residual_now,
      remaining_now: data.standing.remaining_hours_now,
      fully_depreciated: data.standing.fully_depreciated,
    },
    rows: data.valuations.map((row) => ({
      id: row.id,
      kind: row.kind,
      recorded_at: row.recorded_at,
      at: row.hours_at,
      residual_value: row.residual_value,
      remaining: row.remaining_hours,
      amount: row.amount ?? null,
      note: row.note,
      created_by_name: row.created_by_name,
      deletable: row.deletable,
    })),
    priceToCarrier: false,
    pendingAmount: null,
  };
}

function instanceModel(data: InstanceValuation): Model {
  return {
    basis: data.basis,
    usage: data.usage,
    counted: null,
    standing: data.standing,
    rows: data.valuations.map((row) => ({
      id: row.id,
      kind: row.kind,
      recorded_at: row.recorded_at,
      at: row.anchor,
      residual_value: row.residual_value,
      remaining: row.remaining_life,
      amount: row.amount,
      note: row.note,
      created_by_name: row.created_by_name,
      deletable: row.deletable,
    })),
    priceToCarrier: data.price_to_carrier,
    pendingAmount: data.pending_amount,
  };
}

interface CommissionForm {
  newPrice: number;
  fullLife: number;
  worked: number | null;
  paid: number | null;
  note: string | null;
  discardPending: boolean;
}

/** The subject's reads and writes, each answering the subject's whole model. */
function endpoints(subject: ValuationSubject) {
  if (subject.kind === 'printer') {
    const id = subject.id;
    return {
      queryKey: ['printer-depreciation', id],
      load: async () => printerModel(await api.getPrinterDepreciation(id)),
      commission: async (form: CommissionForm) =>
        printerModel(
          await api.commissionPrinter(id, {
            new_price: form.newPrice,
            full_life_hours: form.fullLife,
            worked_hours: form.worked,
            paid_price: form.paid,
            note: form.note,
          }),
        ),
      revalue: async (residual: number, remaining: number, note: string | null) =>
        printerModel(await api.revaluePrinter(id, { residual_value: residual, remaining_hours: remaining, note })),
      remove: async (valuationId: number) => printerModel(await api.deletePrinterValuation(id, valuationId)),
    };
  }
  const id = subject.id;
  return {
    queryKey: ['instance-valuation', id],
    load: async () => instanceModel(await api.getInstanceValuation(id)),
    commission: async (form: CommissionForm) =>
      instanceModel(
        await api.commissionInstance(id, {
          new_price: form.newPrice,
          full_life: form.fullLife,
          worked: form.worked,
          paid_price: form.paid,
          note: form.note,
          discard_pending: form.discardPending,
        }),
      ),
    revalue: async (residual: number, remaining: number, note: string | null) =>
      instanceModel(await api.revalueInstance(id, { residual_value: residual, remaining_life: remaining, note })),
    remove: async (valuationId: number) => instanceModel(await api.deleteInstanceValuation(id, valuationId)),
  };
}

type Endpoints = ReturnType<typeof endpoints>;
type Texts = (key: string, vars?: Record<string, unknown>) => string;

/** A printer speaks in its hours (`printers.depreciation`), an instance in its basis (`spareParts.valuation`). */
function useTexts(subject: ValuationSubject, basis: WearBasis | null): Texts {
  const { t } = useTranslation();
  if (subject.kind === 'printer') return (key, vars) => t(`printers.depreciation.${key}`, vars ?? {});
  const unit = t(`spareParts.valuation.units.${basis ?? 'hours'}`);
  const unitOne = t(`spareParts.valuation.unitOne.${basis ?? 'hours'}`);
  return (key, vars) => t(`spareParts.valuation.${key}`, { ...(vars ?? {}), unit, unitOne });
}

/** `standalone`: the section is a dialog's whole body, so it draws no top rule of its own – the
 *  dialog's header already sets it off (inside a form or a page it follows other content). */
export function ValuationSection({
  subject,
  currency,
  standalone = false,
}: {
  subject: ValuationSubject;
  currency: string;
  standalone?: boolean;
}) {
  const calls = endpoints(subject);
  const queryClient = useQueryClient();
  const { data, isError } = useQuery({ queryKey: calls.queryKey, queryFn: calls.load });
  const text = useTexts(subject, data?.basis ?? null);
  // A valuation changes no stamped print (a print's wear is stamped at its end), so the answer is all to refresh.
  const show = (answer: Model) => {
    queryClient.setQueryData(calls.queryKey, answer);
    // The maintenance page's life list and an install form's money preview read every valuation.
    void queryClient.invalidateQueries({ queryKey: ['spare-parts', 'life'] });
    void queryClient.invalidateQueries({ queryKey: ['spare-parts', 'install-preview'] });
  };
  const props = { subject, calls, currency, text, onDone: show };

  return (
    // The section may sit inside an edit form: Enter in its fields must not save (and close)
    // that form with the commissioning unsent.
    <div
      className={standalone ? 'space-y-3' : 'space-y-3 border-t border-bambu-dark-tertiary pt-4'}
      onKeyDown={(event) => {
        if (event.key === 'Enter' && event.target instanceof HTMLInputElement) event.preventDefault();
      }}
    >
      <div>
        <h3 className="text-sm font-medium text-white">{text('title')}</h3>
        <p className="text-xs text-bambu-gray mt-1">{text('intro')}</p>
      </div>
      {isError && <p className="text-sm text-red-400">{text('loadFailed')}</p>}
      {data && data.basis === null && <p className="text-sm text-bambu-gray">{text('noBasis')}</p>}
      {data && data.basis !== null && data.priceToCarrier && (
        <p className="text-sm text-bambu-gray" data-testid="valuation-price-to-carrier">
          {text('priceToCarrier')}
        </p>
      )}
      {data && data.basis !== null && !data.priceToCarrier && data.standing == null && <Commission data={data} {...props} />}
      {data && data.standing != null && <Standing data={data} {...props} />}
      {data && data.rows.length > 0 && <History data={data} {...props} />}
    </div>
  );
}

type Props = {
  subject: ValuationSubject;
  calls: Endpoints;
  data: Model;
  currency: string;
  text: Texts;
  onDone: (answer: Model) => void;
};

function Commission({ subject, calls, data, currency, text, onDone }: Props) {
  const [newPrice, setNewPrice] = useState<number | null>(null);
  const [fullLife, setFullLife] = useState<number | null>(null);
  const [worked, setWorked] = useState<number | null>(null);
  const [paid, setPaid] = useState<number | null>(null);
  const [note, setNote] = useState('');
  const [discardPending, setDiscardPending] = useState(false);
  const mutation = useMutation({
    mutationFn: () =>
      calls.commission({
        newPrice: newPrice ?? 0,
        fullLife: fullLife ?? 0,
        worked,
        paid,
        note: note.trim() || null,
        discardPending,
      }),
    onSuccess: onDone,
  });
  const key = `${subject.kind}-${subject.id}`;

  const workedNow = worked ?? data.usage;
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
      <p className="text-xs text-bambu-gray">{text('notCommissioned')}</p>
      <div className="grid grid-cols-2 gap-2">
        <label className="text-xs text-bambu-gray" htmlFor={`dep-new-${key}`}>
          {text('newPrice')}
        </label>
        <NumberInput id={`dep-new-${key}`} allowEmpty min={0} step="any" value={newPrice} onChange={setNewPrice} className={INPUT} />
        <label className="text-xs text-bambu-gray" htmlFor={`dep-life-${key}`}>
          {text('fullLife')}
        </label>
        <NumberInput id={`dep-life-${key}`} allowEmpty min={0} step="any" value={fullLife} onChange={setFullLife} className={INPUT} />
        <label className="text-xs text-bambu-gray" htmlFor={`dep-worked-${key}`}>
          {text('worked')}
        </label>
        <NumberInput
          id={`dep-worked-${key}`}
          allowEmpty
          min={0}
          step="any"
          placeholder={units(data.usage)}
          value={worked}
          onChange={setWorked}
          className={INPUT}
        />
        <p className="col-span-2 text-xs text-bambu-gray/70">
          {text('workedHint', { hours: units(data.usage), used: units(data.usage), counted: units(data.counted ?? 0) })}
        </p>
        <label className="text-xs text-bambu-gray" htmlFor={`dep-paid-${key}`}>
          {text('paid')}
        </label>
        <NumberInput id={`dep-paid-${key}`} allowEmpty min={0} step="any" value={paid} onChange={setPaid} className={INPUT} />
        <p className="col-span-2 text-xs text-bambu-gray/70">{text('paidHint')}</p>
        <label className="text-xs text-bambu-gray" htmlFor={`dep-note-${key}`}>
          {text('note')}
        </label>
        <input id={`dep-note-${key}`} maxLength={500} value={note} onChange={(e) => setNote(e.target.value)} className={INPUT} />
      </div>
      {data.pendingAmount != null && (
        <label className="flex items-start gap-2 text-xs text-amber-300">
          <input
            type="checkbox"
            className="mt-0.5 accent-bambu-green"
            checked={discardPending}
            onChange={(e) => setDiscardPending(e.target.checked)}
          />
          {text('discardPending', { amount: formatMoney(data.pendingAmount, currency) })}
        </label>
      )}
      {ready && residual != null && remaining != null && (
        <p className="text-xs text-white" data-testid="commission-preview">
          {remaining > 0 && residual > 0
            ? text('preview', {
                residual: formatMoney(residual, currency),
                hours: units(remaining),
                rate: formatMoney(residual / remaining, currency),
              })
            : text('previewSpent')}
        </p>
      )}
      {mutation.isError && (
        <p role="alert" className="text-sm text-red-400">
          {errorText(mutation.error)}
        </p>
      )}
      <button type="button" className={BUTTON} disabled={!ready || mutation.isPending} onClick={() => mutation.mutate()}>
        {text('commission')}
      </button>
    </div>
  );
}

function Standing({ subject, calls, data, currency, text, onDone }: Props) {
  const standing = data.standing!;
  const latest = data.rows.find((row) => row.id === standing.valuation_id);
  const [revaluing, setRevaluing] = useState(false);
  const [residual, setResidual] = useState<number | null>(null);
  const [remaining, setRemaining] = useState<number | null>(null);
  const [note, setNote] = useState('');
  const mutation = useMutation({
    mutationFn: () => calls.revalue(residual ?? 0, remaining ?? 0, note.trim() || null),
    onSuccess: (answer) => {
      setRevaluing(false);
      onDone(answer);
    },
  });
  const key = `${subject.kind}-${subject.id}`;
  const percent =
    latest && latest.remaining > 0 ? Math.round((1 - standing.remaining_now / latest.remaining) * 100) : 100;

  const open = () => {
    setResidual(Math.round(standing.residual_now * 100) / 100);
    setRemaining(Math.round(standing.remaining_now * 100) / 100);
    setNote('');
    setRevaluing(true);
  };

  return (
    <div className="space-y-2">
      <div data-testid="depreciation-standing" className="space-y-1">
        {standing.fully_depreciated ? (
          <p className="text-sm text-amber-300">{text('fullyDepreciated')}</p>
        ) : (
          <dl className="grid grid-cols-2 gap-x-3 gap-y-1 text-sm">
            <dt className="text-bambu-gray">{text('residualNow')}</dt>
            <dd className="text-white">{formatMoney(standing.residual_now, currency)}</dd>
            <dt className="text-bambu-gray">{text('rate')}</dt>
            <dd className="text-white">{formatMoney(standing.rate, currency)}</dd>
            <dt className="text-bambu-gray">{text('remaining')}</dt>
            <dd className="text-white">{text('hours', { hours: units(standing.remaining_now) })}</dd>
            <dd className="col-span-2 text-xs text-bambu-gray">{text('depreciated', { percent })}</dd>
          </dl>
        )}
      </div>
      {!revaluing && (
        <button type="button" className={SECONDARY} onClick={open}>
          {text('revalue')}
        </button>
      )}
      {revaluing && (
        <div className="space-y-2">
          <div className="grid grid-cols-2 gap-2">
            <label className="text-xs text-bambu-gray" htmlFor={`dep-residual-${key}`}>
              {text('residualValue')}
            </label>
            <NumberInput id={`dep-residual-${key}`} allowEmpty min={0} step="any" value={residual} onChange={setResidual} className={INPUT} />
            <label className="text-xs text-bambu-gray" htmlFor={`dep-remaining-${key}`}>
              {text('remainingHours')}
            </label>
            <NumberInput id={`dep-remaining-${key}`} allowEmpty min={0} step="any" value={remaining} onChange={setRemaining} className={INPUT} />
            <label className="text-xs text-bambu-gray" htmlFor={`dep-revalue-note-${key}`}>
              {text('note')}
            </label>
            <input id={`dep-revalue-note-${key}`} maxLength={500} value={note} onChange={(e) => setNote(e.target.value)} className={INPUT} />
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
              {text('saveValuation')}
            </button>
            <button type="button" className={SECONDARY} onClick={() => setRevaluing(false)}>
              {text('cancel')}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

const KIND_KEY = {
  commission: 'kindCommission',
  revaluation: 'kindRevaluation',
  addition: 'kindAddition',
  removal: 'kindRemoval',
} as const;

function History({ calls, data, currency, text, onDone }: Props) {
  const { data: settings } = useUiPreferences();
  const dateFormat = settings?.date_format || 'system';
  const [confirming, setConfirming] = useState<number | null>(null);
  const mutation = useMutation({
    mutationFn: (valuationId: number) => calls.remove(valuationId),
    onSuccess: (answer) => {
      setConfirming(null);
      onDone(answer);
    },
  });

  return (
    <div className="space-y-1">
      <h4 className="text-xs font-medium text-bambu-gray">{text('history')}</h4>
      <ul className="space-y-1">
        {data.rows.map((row) => (
          <li key={row.id} data-testid={`valuation-row-${row.id}`} className="text-xs text-bambu-gray">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-white">{text(KIND_KEY[row.kind])}</span>
              {row.amount != null && <span className="text-white">{formatMoney(row.amount, currency)}</span>}
              <span>{formatDateOnly(row.recorded_at, undefined, dateFormat)}</span>
              <span>{text('atHours', { hours: units(row.at) })}</span>
              <span>
                {text('rowValue', {
                  residual: formatMoney(row.residual_value, currency),
                  hours: units(row.remaining),
                })}
              </span>
              {row.created_by_name && <span>{row.created_by_name}</span>}
              {row.deletable && confirming !== row.id && (
                <button
                  type="button"
                  aria-label={text('deleteValuation')}
                  data-hint={text('deleteValuation')}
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
                  {row.kind === 'commission' ? text('confirmDeleteCommission') : text('confirmDelete')}
                </span>
                <button
                  type="button"
                  className="px-2 py-1 rounded bg-red-600 text-white"
                  disabled={mutation.isPending}
                  onClick={() => mutation.mutate(row.id)}
                >
                  {text('delete')}
                </button>
                <button type="button" className={SECONDARY} onClick={() => setConfirming(null)}>
                  {text('cancel')}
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
