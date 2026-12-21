/**
 * A receipt: parts into the stock in one act. A date (today unless changed), a supplier and a
 * note; rows of an item (picked from the catalog, or found-or-added there), a quantity — whole
 * for a part installed in a printer — and a unit price, which is required and may be 0. The form
 * shows each row's quantity × price; the receipt's total is the server's, said after saving.
 * An accessory's row takes its serials, one per unit, and says when its price will go into the
 * printer it is installed on (it is not depreciated separately).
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
  /** An accessory's serials as typed: commas or new lines between them. */
  serials: string;
}

/** The serials typed in a row, in order, empty ones dropped. */
function serialsOf(row: Row): string[] {
  return row.serials
    .split(/[,\n]/)
    .map((serial) => serial.trim())
    .filter(Boolean);
}

function isAccessory(item: SparePartItem | null): boolean {
  return item != null && item.kind !== 'part';
}

/** What is wrong with a row, as the form says it — or null when it can be sent. */
function rowProblem(row: Row): string | null {
  if (!row.item) return 'chooseItem';
  const quantity = Number(row.quantity);
  if (!row.quantity.trim() || !Number.isFinite(quantity) || quantity <= 0) return 'quantityAboveZero';
  if (row.item.installable && !Number.isInteger(quantity)) return 'wholeUnits';
  if (isAccessory(row.item) && serialsOf(row).length > quantity) return 'tooManySerials';
  if (!row.price.trim()) return 'priceRequired';
  const price = Number(row.price);
  if (!Number.isFinite(price) || price < 0) return 'priceNotNegative';
  return null;
}

export function ReceiptModal({
  groups,
  onClose,
  initialSerial,
}: {
  groups: SparePartGroup[];
  onClose: () => void;
  /** A serial a printer reported that the stock lacks: the first row starts with it. */
  initialSerial?: string;
}) {
  const { t } = useTranslation();
  const { showToast } = useToast();
  const queryClient = useQueryClient();
  const { data: settings } = useUiPreferences();
  const nextKey = useRef(1);
  const [day, setDay] = useState(todayValue());
  const [supplier, setSupplier] = useState('');
  const [note, setNote] = useState('');
  const [rows, setRows] = useState<Row[]>([{ key: 0, item: null, quantity: '1', price: '', serials: initialSerial ?? '' }]);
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
        lines: rows.map((row) => ({
          item_id: row.item!.id,
          quantity: Number(row.quantity),
          unit_price: Number(row.price),
          ...(isAccessory(row.item) ? { serials: serialsOf(row) } : {}),
        })),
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
    <Modal bodyClassName="p-4" title={t('spareParts.receipt.title')} icon={<PackagePlus className="w-5 h-5 text-bambu-green" />} onClose={onClose} size="3xl">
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
                {isAccessory(row.item) && (
                  <div className="space-y-1">
                    <label htmlFor={`receipt-serials-${row.key}`} className={LABEL}>{t('spareParts.receipt.serials')}</label>
                    <textarea
                      id={`receipt-serials-${row.key}`}
                      rows={2}
                      value={row.serials}
                      aria-describedby={`receipt-serials-hint-${row.key}`}
                      onChange={(e) => change(row.key, { serials: e.target.value })}
                      className={DOWNTIME_FIELD}
                    />
                    <p id={`receipt-serials-hint-${row.key}`} className="text-xs text-bambu-gray">
                      {t('spareParts.receipt.serialsHint')}
                    </p>
                  </div>
                )}
                {isAccessory(row.item) && !row.item!.depreciate_separately && (
                  <p
                    role="status"
                    data-testid={`receipt-not-separate-${index}`}
                    className="text-sm text-amber-700 dark:text-amber-300"
                  >
                    {t('spareParts.receipt.notSeparate', { name: row.item!.name })}
                  </p>
                )}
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
            setRows((list) => [...list, { key, item: null, quantity: '1', price: '', serials: '' }]);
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
