/**
 * An inventory of the items listed: what is in stock now beside what was counted. A consumable is
 * counted by quantity; for a part installed in a printer the person ticks the parts that are
 * missing and says how many were found beyond the books. What was found takes a unit price, the
 * last receipt's by default. What the dialog showed is sent as `expected`: it is what the dialog
 * read when it opened, and nothing reads it again behind the person's count. A stock that moved
 * since refuses the count (409 `stock_changed`); the dialog reads anew only the rows the server
 * names, starts those over and marks them, and says so — the other rows keep what was counted.
 * A count starts from the exact stock, so a row left as it is records no difference.
 */
import { useState, type FormEvent } from 'react';
import { useMutation, useQueries, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { ClipboardCheck, X } from 'lucide-react';
import { api, ApiError, type SparePartItemStock, type SparePartStockRow } from '../../api/client';
import { useToast } from '../../contexts/ToastContext';
import { Button } from '../Button';
import { Modal } from '../Modal';
import { DOWNTIME_FIELD } from '../downtime/causes';
import { formatQuantity } from './stockFormat';

const LABEL = 'block text-xs text-bambu-gray';

interface Count {
  counted: string;
  missing: number[];
  surplus: string;
  price: string;
}

function freshCount(stock: SparePartItemStock): Count {
  return {
    counted: String(stock.new),
    missing: [],
    surplus: '0',
    price: stock.last_receipt_price != null ? String(stock.last_receipt_price) : '',
  };
}

/** How many parts were found beyond what the stock says, as typed. */
function foundCount(stock: SparePartItemStock, count: Count): number {
  if (stock.item.installable) return Number(count.surplus) || 0;
  return Math.max(0, Number(count.counted) - stock.new);
}

/** The stock as the count read it — its own key, outside `['spare-parts']`, so no write elsewhere
 *  reads it again; gone when the dialog closes, so the next count reads it fresh. */
const countKey = (itemId: number) => ['inventory-count', itemId] as const;
const countQuery = (itemId: number) => ({
  queryKey: countKey(itemId),
  queryFn: () => api.getSparePartItemStock(itemId),
  staleTime: Infinity,
  gcTime: 0,
  refetchOnWindowFocus: false,
  refetchOnReconnect: false,
});

export function InventoryModal({ rows, onClose }: { rows: SparePartStockRow[]; onClose: () => void }) {
  const { t } = useTranslation();
  const { showToast } = useToast();
  const queryClient = useQueryClient();
  const [itemIds, setItemIds] = useState(() => rows.map((row) => row.id));
  const [counts, setCounts] = useState<Record<number, Count>>({});
  const [note, setNote] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [changed, setChanged] = useState<number[]>([]);

  const stocks = useQueries({ queries: itemIds.map(countQuery) });
  const loaded = stocks.map((query) => query.data).filter((stock): stock is SparePartItemStock => !!stock);
  const ready = loaded.length === itemIds.length;

  // An item's count starts from what the stock says until the person changes it, and again once
  // its stock was read anew.
  const countOf = (stock: SparePartItemStock): Count => counts[stock.item.id] ?? freshCount(stock);
  const change = (stock: SparePartItemStock, patch: Partial<Count>) =>
    setCounts((current) => ({ ...current, [stock.item.id]: { ...(current[stock.item.id] ?? freshCount(stock)), ...patch } }));

  const save = useMutation({
    mutationFn: () =>
      api.countSpareParts({
        note: note.trim() || null,
        lines: loaded.map((stock) => {
          const count = countOf(stock);
          const found = foundCount(stock, count);
          const price = found > 0 && count.price.trim() ? Number(count.price) : undefined;
          const expected = stock.new + stock.used;
          return stock.item.installable
            ? { item_id: stock.item.id, expected, missing_instance_ids: count.missing, surplus: found, unit_price: price }
            : { item_id: stock.item.id, expected, counted: Number(count.counted), unit_price: price };
        }),
      }),
    onSuccess: (result) => {
      void queryClient.invalidateQueries({ queryKey: ['spare-parts'] });
      showToast(t('spareParts.inventory.saved', { code: result.acts[0].code }), 'success');
      onClose();
    },
    onError: async (e: Error) => {
      if (e instanceof ApiError && e.code === 'stock_changed') {
        // The rows the server names showed something else: read those again and count them over.
        const named = (e.stockRows ?? []).filter((row) => row.kind === 'spare_part').map((row) => row.id);
        const again = named.length ? named.filter((id) => itemIds.includes(id)) : itemIds;
        await Promise.all(again.map((itemId) => queryClient.fetchQuery({ ...countQuery(itemId), staleTime: 0 })));
        void queryClient.invalidateQueries({ queryKey: ['spare-parts'] });
        setCounts((current) => Object.fromEntries(Object.entries(current).filter(([id]) => !again.includes(Number(id)))));
        setChanged(again);
        setError(null);
        return;
      }
      setError(e.message);
    },
  });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    for (const stock of loaded) {
      const count = countOf(stock);
      if (stock.item.installable) {
        const surplus = Number(count.surplus);
        if (!Number.isInteger(surplus) || surplus < 0) {
          setError(t('spareParts.inventory.wholeUnits'));
          return;
        }
      } else {
        const counted = Number(count.counted);
        if (!count.counted.trim() || !Number.isFinite(counted) || counted < 0) {
          setError(t('spareParts.inventory.countedNotNegative'));
          return;
        }
      }
      if (foundCount(stock, count) > 0 && !count.price.trim()) {
        setError(t('spareParts.inventory.priceRequired', { name: stock.item.name }));
        return;
      }
    }
    setError(null);
    setChanged([]);
    save.mutate();
  };

  return (
    <Modal bodyClassName="p-4" title={t('spareParts.inventory.title')} icon={<ClipboardCheck className="w-5 h-5 text-bambu-green" />} onClose={onClose} size="3xl">
      <form className="space-y-4" onSubmit={submit} noValidate>
        {changed.length > 0 && (
          <p role="status" className="rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-sm text-amber-700 dark:text-amber-300">
            {t('spareParts.inventory.stockChanged')}
          </p>
        )}
        {!ready ? (
          <p className="text-sm text-bambu-gray">{t('common.loading')}</p>
        ) : (
          <ul className="space-y-3">
            {loaded.map((stock) => {
              const count = countOf(stock);
              const inStock = stock.instances.filter((instance) => instance.state === 'new' || instance.state === 'used');
              const found = foundCount(stock, count);
              return (
                <li key={stock.item.id} data-testid={`inventory-item-${stock.item.id}`} className="space-y-2 rounded-lg border border-bambu-dark-tertiary p-3">
                  <div className="flex items-start justify-between gap-2">
                    <div>
                      <p className="font-medium text-white">{stock.item.name}</p>
                      <p className="text-xs text-bambu-gray" data-testid={`inventory-expected-${stock.item.id}`}>
                        {stock.item.installable
                          ? t('spareParts.inventory.inStockInstallable', { new: formatQuantity(stock.new), used: stock.used })
                          : t('spareParts.inventory.inStock', { quantity: formatQuantity(stock.new), unit: stock.item.unit })}
                      </p>
                      {changed.includes(stock.item.id) && (
                        <p className="text-xs text-amber-600 dark:text-amber-400">{t('spareParts.inventory.rowChanged')}</p>
                      )}
                    </div>
                    {itemIds.length > 1 && (
                      <button
                        type="button"
                        onClick={() => setItemIds((ids) => ids.filter((id) => id !== stock.item.id))}
                        aria-label={t('spareParts.inventory.leaveOut', { name: stock.item.name })}
                        data-hint={t('spareParts.inventory.leaveOut', { name: stock.item.name })}
                        className="rounded p-1 text-bambu-gray transition-colors hover:bg-bambu-dark-tertiary hover:text-white"
                      >
                        <X className="w-4 h-4" />
                      </button>
                    )}
                  </div>
                  {stock.item.installable ? (
                    <>
                      {inStock.length > 0 && (
                        <fieldset className="space-y-1">
                          <legend className={LABEL}>{t('spareParts.inventory.missing')}</legend>
                          <ul className="flex flex-wrap gap-x-4 gap-y-1">
                            {inStock.map((instance) => (
                              <li key={instance.id}>
                                <label className="flex items-center gap-2 text-sm text-white">
                                  <input
                                    type="checkbox"
                                    className="accent-bambu-green"
                                    checked={count.missing.includes(instance.id)}
                                    onChange={(e) =>
                                      change(stock, {
                                        missing: e.target.checked
                                          ? [...count.missing, instance.id]
                                          : count.missing.filter((id) => id !== instance.id),
                                      })
                                    }
                                  />
                                  {instance.code}
                                  {instance.label && <span className="text-bambu-gray">{instance.label}</span>}
                                  <span className="text-xs text-bambu-gray">{t(`spareParts.instanceState.${instance.state}`)}</span>
                                </label>
                              </li>
                            ))}
                          </ul>
                        </fieldset>
                      )}
                      <div className="space-y-1">
                        <label htmlFor={`inventory-surplus-${stock.item.id}`} className={LABEL}>{t('spareParts.inventory.surplus')}</label>
                        <input
                          id={`inventory-surplus-${stock.item.id}`}
                          type="number"
                          min={0}
                          step={1}
                          value={count.surplus}
                          onChange={(e) => change(stock, { surplus: e.target.value })}
                          className={`${DOWNTIME_FIELD} w-28`}
                        />
                      </div>
                    </>
                  ) : (
                    <div className="space-y-1">
                      <label htmlFor={`inventory-counted-${stock.item.id}`} className={LABEL}>{t('spareParts.inventory.counted')}</label>
                      <div className="flex items-center gap-1.5">
                        <input
                          id={`inventory-counted-${stock.item.id}`}
                          type="number"
                          min={0}
                          step="any"
                          value={count.counted}
                          onChange={(e) => change(stock, { counted: e.target.value })}
                          className={`${DOWNTIME_FIELD} w-28`}
                        />
                        <span className="text-xs text-bambu-gray">{stock.item.unit}</span>
                      </div>
                    </div>
                  )}
                  {found > 0 && (
                    <div className="space-y-1">
                      <label htmlFor={`inventory-price-${stock.item.id}`} className={LABEL}>{t('spareParts.inventory.unitPrice')}</label>
                      <input
                        id={`inventory-price-${stock.item.id}`}
                        type="number"
                        min={0}
                        step="any"
                        value={count.price}
                        onChange={(e) => change(stock, { price: e.target.value })}
                        className={`${DOWNTIME_FIELD} w-32`}
                      />
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        )}

        <div className="space-y-1">
          <label htmlFor="inventory-note" className={LABEL}>{t('spareParts.inventory.note')}</label>
          <textarea id="inventory-note" rows={2} maxLength={4000} value={note} onChange={(e) => setNote(e.target.value)} className={DOWNTIME_FIELD} />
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
          <Button type="submit" disabled={save.isPending || !ready}>
            {t('spareParts.inventory.save')}
          </Button>
        </div>
      </form>
    </Modal>
  );
}
