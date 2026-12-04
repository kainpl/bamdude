import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Loader2, X } from 'lucide-react';
import { api } from '../../api/client';
import type { PickableProduct, PickableRow, StockChangedRow, StockPickPurpose } from '../../api/client';
import type { TFunction } from 'i18next';
import { Button } from '../Button';
import { lineConfigLabel } from '../projects/lineConfigLabel';
import { LoadFailedNote } from '../workshop/LoadFailedNote';
import { pickKey, qtyValid } from './stockPick';
import type { PickedRow } from './stockPick';

const FIELD_CLASS =
  'w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:border-bambu-green focus:outline-none';
const PER_PAGE = 25;

/** The picker's rows of one product: a position's free row, its «from reserve» row (an
 *  issue only), each counted part with a balance. */
function choicesOf(product: PickableProduct, purpose: StockPickPurpose, t: TFunction) {
  const out: { key: string; row: PickableRow; fromReserve: boolean; label: string; amount: string }[] = [];
  for (const row of product.rows) {
    const caption = row.kind === 'item' ? lineConfigLabel(row.configuration ?? undefined, 'product', t) : '';
    const sku = row.kind === 'item' && row.sku && row.sku !== product.sku ? row.sku : '';
    const label = [row.label, sku, caption].filter(Boolean).join(' · ');
    if (row.free > 0)
      out.push({ key: pickKey(row.kind, row.id, false), row, fromReserve: false, label, amount: t('stock.batch.free', { n: row.free }) });
    if (purpose === 'issue' && row.kind === 'item' && row.manual_reserved > 0)
      out.push({
        key: pickKey(row.kind, row.id, true),
        row,
        fromReserve: true,
        label: `${label} · ${t('stock.batch.fromReserve')}`,
        amount: t('stock.batch.manual', { n: row.manual_reserved }),
      });
  }
  return out;
}

/**
 * Pick the rows of a write-off or an issue (spec workshop-write-offs-and-manual-issue,
 * items 22–23): the shelves the server pages by product — a product's rows are never split
 * — and, under them, everything picked so far, from any page or search, with its quantity.
 *
 * ⚠️ `expected` is what THIS read showed; the server refuses the whole request when a shelf
 * changed since (`stock_changed`) and the dialog hands the changed rows back through
 * `changed`.
 */
export function StockPicker({
  purpose,
  selection,
  onChange,
  defaultQty,
  changed,
  disabled = false,
}: {
  purpose: StockPickPurpose;
  selection: Map<string, PickedRow>;
  onChange: (next: Map<string, PickedRow>) => void;
  /** `free` — a ticked row starts at everything there (a write-off to zero); `empty` — at nothing. */
  defaultQty: 'free' | 'empty';
  /** Rows the server found changed at the last send, by key. */
  changed?: Map<string, StockChangedRow>;
  disabled?: boolean;
}) {
  const { t } = useTranslation();
  const [q, setQ] = useState('');
  const [page, setPage] = useState(1);
  const shelves = useQuery({
    queryKey: ['stock-pickable', purpose, q.trim(), page],
    queryFn: () => api.getStockPickable({ purpose, q: q.trim() || undefined, page, per_page: PER_PAGE }),
    placeholderData: (previous) => previous,
  });
  const last = shelves.data?.meta.last_page ?? 1;

  const pick = (product: PickableProduct, choice: ReturnType<typeof choicesOf>[number]) => {
    const expected = choice.fromReserve ? choice.row.manual_reserved : choice.row.free;
    return {
      kind: choice.row.kind,
      id: choice.row.id,
      label: choice.label,
      productName: product.product_name,
      qty: defaultQty === 'free' ? expected : '',
      expected,
      fromReserve: choice.fromReserve,
    } satisfies PickedRow;
  };
  const toggle = (product: PickableProduct, choices: ReturnType<typeof choicesOf>, on: boolean) => {
    const next = new Map(selection);
    for (const choice of choices) {
      if (on && !next.has(choice.key)) next.set(choice.key, pick(product, choice));
      if (!on) next.delete(choice.key);
    }
    onChange(next);
  };
  const setQty = (key: string, value: string) => {
    const row = selection.get(key);
    if (!row) return;
    const next = new Map(selection);
    next.set(key, { ...row, qty: value.trim() === '' ? '' : Number(value) });
    onChange(next);
  };
  const remove = (key: string) => {
    const next = new Map(selection);
    next.delete(key);
    onChange(next);
  };

  const pageItems = shelves.data?.items ?? [];
  const pageChoices = pageItems.map((product) => ({ product, choices: choicesOf(product, purpose, t) }));
  const pageKeys = pageChoices.flatMap(({ choices }) => choices.map((choice) => choice.key));
  const pageAll = pageKeys.length > 0 && pageKeys.every((key) => selection.has(key));
  const pageSome = pageKeys.some((key) => selection.has(key));
  /** «Select all on this page» (spec item 23): every row of the products on screen. */
  const togglePage = (on: boolean) => {
    const next = new Map(selection);
    for (const { product, choices } of pageChoices) {
      for (const choice of choices) {
        if (on && !next.has(choice.key)) next.set(choice.key, pick(product, choice));
        if (!on) next.delete(choice.key);
      }
    }
    onChange(next);
  };

  const picked = [...selection.entries()];
  const units = picked.reduce((sum, [, row]) => sum + (qtyValid(row) ? (row.qty as number) : 0), 0);

  return (
    <div className="col-span-full space-y-3">
      <input
        type="search"
        aria-label={t('stock.batch.search')}
        placeholder={t('stock.batch.search')}
        value={q}
        onChange={(e) => {
          setQ(e.target.value);
          setPage(1);
        }}
        className={FIELD_CLASS}
      />
      {pageKeys.length > 0 && (
        <label className="flex items-center gap-2 text-sm text-bambu-gray-light">
          <input
            type="checkbox"
            checked={pageAll}
            ref={(el) => {
              if (el) el.indeterminate = pageSome && !pageAll;
            }}
            disabled={disabled}
            onChange={() => togglePage(!pageAll)}
          />
          {t('stock.batch.selectPage')}
        </label>
      )}
      <div className="max-h-72 overflow-y-auto rounded-lg border border-bambu-dark-tertiary" data-testid="stock-picker-shelves">
        {shelves.isError && !shelves.isFetching ? (
          <div className="p-3">
            <LoadFailedNote message={t('stock.batch.loadFailed')} onRetry={() => shelves.refetch()} />
          </div>
        ) : !shelves.data ? (
          <p role="status" className="flex items-center gap-2 p-3 text-sm text-bambu-gray">
            <Loader2 className="w-4 h-4 animate-spin" />
            {t('stock.move.reading')}
          </p>
        ) : shelves.data.items.length === 0 ? (
          <p className="p-3 text-sm text-bambu-gray">{t('stock.batch.empty')}</p>
        ) : (
          <ul className="divide-y divide-bambu-dark-tertiary">
            {shelves.data.items.map((product) => {
              const choices = choicesOf(product, purpose, t);
              const all = choices.length > 0 && choices.every((choice) => selection.has(choice.key));
              const some = choices.some((choice) => selection.has(choice.key));
              return (
                <li key={product.product_id} className="p-2">
                  <label className="flex items-center gap-2 text-sm font-medium text-white">
                    <input
                      type="checkbox"
                      checked={all}
                      ref={(el) => {
                        if (el) el.indeterminate = some && !all;
                      }}
                      disabled={disabled}
                      onChange={() => toggle(product, choices, !all)}
                    />
                    {product.product_name}
                    {product.sku && <span className="text-xs text-bambu-gray">{product.sku}</span>}
                  </label>
                  <ul className="mt-1 space-y-1 pl-6">
                    {choices.map((choice) => (
                      <li key={choice.key}>
                        <label className="flex items-center gap-2 text-sm text-bambu-gray-light">
                          <input
                            type="checkbox"
                            checked={selection.has(choice.key)}
                            disabled={disabled}
                            onChange={(e) => toggle(product, [choice], e.target.checked)}
                          />
                          <span>{choice.label}</span>
                          <span className="ml-auto tabular-nums text-xs text-bambu-gray">{choice.amount}</span>
                        </label>
                      </li>
                    ))}
                  </ul>
                </li>
              );
            })}
          </ul>
        )}
      </div>
      {last > 1 && (
        <div className="flex items-center justify-end gap-2 text-xs text-bambu-gray">
          <Button size="sm" variant="ghost" disabled={page <= 1} onClick={() => setPage(page - 1)}>
            {t('common.previous')}
          </Button>
          <span>{t('stock.batch.page', { page, last })}</span>
          <Button size="sm" variant="ghost" disabled={page >= last} onClick={() => setPage(page + 1)}>
            {t('common.next')}
          </Button>
        </div>
      )}

      <section aria-label={t('stock.batch.pickedTitle')} data-testid="stock-picker-picked">
        <h3 className="mb-1 text-sm font-medium text-white">
          {t('stock.batch.picked', { count: picked.length, units })}
        </h3>
        {picked.length === 0 ? (
          <p className="text-sm text-bambu-gray">{t('stock.batch.noneYet')}</p>
        ) : (
          <ul className="space-y-1">
            {picked.map(([key, row]) => {
              const name = `${row.productName} · ${row.label}`;
              const change = changed?.get(key);
              const invalid = row.qty !== '' && !qtyValid(row);
              return (
                <li key={key} className="flex flex-wrap items-center gap-2 text-sm" data-changed={change ? true : undefined}>
                  <span className="min-w-0 flex-1 text-bambu-gray-light">{name}</span>
                  {change && (
                    <span className="text-xs text-status-warning">
                      {t('stock.batch.changed', { expected: change.expected, current: change.current })}
                    </span>
                  )}
                  <input
                    type="number"
                    min={1}
                    max={row.expected}
                    aria-label={t('stock.batch.qtyLabel', { row: name })}
                    value={row.qty}
                    disabled={disabled}
                    aria-invalid={invalid || undefined}
                    onChange={(e) => setQty(key, e.target.value)}
                    className={`${FIELD_CLASS} w-24 tabular-nums`}
                  />
                  <span className={`w-20 text-xs ${invalid ? 'text-status-warning' : 'text-bambu-gray'}`}>
                    {t('stock.batch.of', { n: row.expected })}
                  </span>
                  <Button
                    size="sm"
                    variant="ghost"
                    aria-label={t('stock.batch.remove', { row: name })}
                    disabled={disabled}
                    onClick={() => remove(key)}
                  >
                    <X className="w-4 h-4" />
                  </Button>
                </li>
              );
            })}
          </ul>
        )}
      </section>
    </div>
  );
}
