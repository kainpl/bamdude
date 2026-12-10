/**
 * A receipt: parts into the stock in one act. A date (today unless changed), a supplier and a
 * note; rows of an item (picked from the catalog, or found-or-added there), a quantity — whole
 * for a part installed in a printer — and a unit price, which is required and may be 0. The form
 * shows each row's quantity × price; the receipt's total is the server's, said after saving.
 */
import { useRef, useState, type FormEvent } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { PackagePlus, Plus, Trash2 } from 'lucide-react';
import { api, type SparePartGroup, type SparePartItem } from '../../api/client';
import { useToast } from '../../contexts/ToastContext';
import { useUiPreferences } from '../../hooks/useUiPreferences';
import { formatMoney } from '../../utils/currency';
import { Button } from '../Button';
import { Modal } from '../Modal';
import { DOWNTIME_FIELD } from '../downtime/causes';
import { ItemForm } from './ItemForm';
import { ItemPicker } from './ItemPicker';
import { dayMoment, todayValue } from './stockFormat';

const LABEL = 'block text-xs text-bambu-gray';

interface Row {
  key: number;
  item: SparePartItem | null;
  quantity: string;
  price: string;
}

/** What is wrong with a row, as the form says it — or null when it can be sent. */
function rowProblem(row: Row): string | null {
  if (!row.item) return 'chooseItem';
  const quantity = Number(row.quantity);
  if (!row.quantity.trim() || !Number.isFinite(quantity) || quantity <= 0) return 'quantityAboveZero';
  if (row.item.installable && !Number.isInteger(quantity)) return 'wholeUnits';
  if (!row.price.trim()) return 'priceRequired';
  const price = Number(row.price);
  if (!Number.isFinite(price) || price < 0) return 'priceNotNegative';
  return null;
}

export function ReceiptModal({ groups, onClose }: { groups: SparePartGroup[]; onClose: () => void }) {
  const { t } = useTranslation();
  const { showToast } = useToast();
  const queryClient = useQueryClient();
  const { data: settings } = useUiPreferences();
  const nextKey = useRef(1);
  const [day, setDay] = useState(todayValue());
  const [supplier, setSupplier] = useState('');
  const [note, setNote] = useState('');
  const [rows, setRows] = useState<Row[]>([{ key: 0, item: null, quantity: '1', price: '' }]);
  const [adding, setAdding] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

  const change = (key: number, patch: Partial<Row>) =>
    setRows((list) => list.map((row) => (row.key === key ? { ...row, ...patch } : row)));

  const save = useMutation({
    mutationFn: () =>
      api.receiveSpareParts({
        occurred_at: dayMoment(day),
        supplier: supplier.trim() || null,
        note: note.trim() || null,
        lines: rows.map((row) => ({ item_id: row.item!.id, quantity: Number(row.quantity), unit_price: Number(row.price) })),
      }),
    onSuccess: (result) => {
      void queryClient.invalidateQueries({ queryKey: ['spare-parts'] });
      const act = result.acts[0];
      showToast(t('spareParts.receipt.saved', { code: act.code, total: formatMoney(act.amount ?? 0, settings?.currency) }), 'success');
      onClose();
    },
    onError: (e: Error) => setError(e.message),
  });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    for (const row of rows) {
      const problem = rowProblem(row);
      if (problem) {
        setError(t(`spareParts.receipt.${problem}`));
        return;
      }
    }
    setError(null);
    save.mutate();
  };

  return (
    <Modal title={t('spareParts.receipt.title')} icon={<PackagePlus className="w-5 h-5 text-bambu-green" />} onClose={onClose} size="3xl">
      <form className="space-y-4" onSubmit={submit} noValidate>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-[10rem_1fr]">
          <div className="space-y-1">
            <label htmlFor="receipt-date" className={LABEL}>{t('spareParts.receipt.date')}</label>
            <input id="receipt-date" type="date" value={day} max={todayValue()} onChange={(e) => setDay(e.target.value)} className={DOWNTIME_FIELD} />
          </div>
          <div className="space-y-1">
            <label htmlFor="receipt-supplier" className={LABEL}>{t('spareParts.receipt.supplier')}</label>
            <input id="receipt-supplier" type="text" maxLength={200} value={supplier} onChange={(e) => setSupplier(e.target.value)} className={DOWNTIME_FIELD} />
          </div>
        </div>

        <ul className="space-y-3">
          {rows.map((row, index) => {
            const quantity = Number(row.quantity);
            const price = Number(row.price);
            const rowTotal = row.price.trim() && Number.isFinite(quantity) && Number.isFinite(price) ? quantity * price : null;
            return (
              <li key={row.key} data-testid={`receipt-row-${index}`} className="space-y-2 rounded-lg border border-bambu-dark-tertiary p-3">
                <div className="flex items-start gap-2">
                  <div className="min-w-0 flex-1">
                    <ItemPicker printerModel={null} chosen={row.item} onChoose={(item) => change(row.key, { item })} disabled={save.isPending} />
                  </div>
                  {rows.length > 1 && (
                    <button
                      type="button"
                      onClick={() => setRows((list) => list.filter((r) => r.key !== row.key))}
                      aria-label={t('spareParts.receipt.removeRow', { n: index + 1 })}
                      data-hint={t('spareParts.receipt.removeRow', { n: index + 1 })}
                      className="rounded p-1.5 text-bambu-gray transition-colors hover:bg-bambu-dark-tertiary hover:text-red-400"
                    >
                      <Trash2 className="w-4 h-4" />
                    </button>
                  )}
                </div>
                {!row.item && (
                  <Button type="button" size="sm" variant="ghost" onClick={() => setAdding(row.key)}>
                    <Plus className="w-4 h-4" />
                    {t('spareParts.receipt.newItem')}
                  </Button>
                )}
                <div className="flex flex-wrap items-end gap-3">
                  <div className="space-y-1">
                    <label htmlFor={`receipt-quantity-${row.key}`} className={LABEL}>{t('spareParts.receipt.quantity')}</label>
                    <div className="flex items-center gap-1.5">
                      <input
                        id={`receipt-quantity-${row.key}`}
                        type="number"
                        min={0}
                        step={row.item?.installable ? 1 : 'any'}
                        value={row.quantity}
                        onChange={(e) => change(row.key, { quantity: e.target.value })}
                        className={`${DOWNTIME_FIELD} w-28`}
                      />
                      {row.item && <span className="text-xs text-bambu-gray">{row.item.unit}</span>}
                    </div>
                  </div>
                  <div className="space-y-1">
                    <label htmlFor={`receipt-price-${row.key}`} className={LABEL}>{t('spareParts.receipt.unitPrice')}</label>
                    <input
                      id={`receipt-price-${row.key}`}
                      type="number"
                      min={0}
                      step="any"
                      value={row.price}
                      onChange={(e) => change(row.key, { price: e.target.value })}
                      className={`${DOWNTIME_FIELD} w-32`}
                    />
                  </div>
                  <p className="pb-2 text-sm text-bambu-gray tabular-nums" data-testid={`receipt-row-total-${index}`}>
                    {rowTotal !== null ? formatMoney(rowTotal, settings?.currency) : '–'}
                  </p>
                </div>
              </li>
            );
          })}
        </ul>
        <Button
          type="button"
          size="sm"
          variant="secondary"
          onClick={() => {
            const key = nextKey.current++;
            setRows((list) => [...list, { key, item: null, quantity: '1', price: '' }]);
          }}
        >
          <Plus className="w-4 h-4" />
          {t('spareParts.receipt.addRow')}
        </Button>

        <div className="space-y-1">
          <label htmlFor="receipt-note" className={LABEL}>{t('spareParts.receipt.note')}</label>
          <textarea id="receipt-note" rows={2} maxLength={4000} value={note} onChange={(e) => setNote(e.target.value)} className={DOWNTIME_FIELD} />
        </div>

        {error && (
          <p role="alert" className="text-sm text-red-400">
            {error}
          </p>
        )}
        <div className="flex justify-end gap-2">
          <Button type="button" variant="secondary" onClick={onClose} disabled={save.isPending}>
            {t('common.cancel')}
          </Button>
          <Button type="submit" disabled={save.isPending}>
            {t('spareParts.receipt.save')}
          </Button>
        </div>
      </form>
      {adding !== null && (
        <ItemForm
          groups={groups}
          onClose={() => setAdding(null)}
          onFound={(item) => change(adding, { item })}
        />
      )}
    </Modal>
  );
}
