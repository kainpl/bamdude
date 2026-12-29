import { useState, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import type { MergeChoice, MergeDifference, MergeOrder, MergeTaken, ProductMergePreview } from '../../../api/client';
import { SectionLink } from '../../workshop/SectionLink';
import { reasonText } from '../partBinding';

/** A long list is cut: a product can be in hundreds of orders. */
const SHOWN = 10;

/** Everything the merge will do, before it is done. */
export function MergeChanges({ shown }: { shown: ProductMergePreview }) {
  const { t } = useTranslation();
  const { first, second, orders, stock, files, card } = shown;

  const said = (choices: MergeChoice[], nothing = t('products.mergeProduct.noVariants')) =>
    choices.map(({ group, option }) => `${group}: ${option}`).join(', ') || nothing;
  const move = (before: MergeChoice[], after: MergeChoice[] | null, nothing?: string) => `${said(before, nothing)} → ${said(after ?? [], nothing)}`;
  const pcs = (count: number) => t('products.mergeProduct.pcs', { count });

  const orderLink = (order: { project_id: number; code: string; name: string }) => (
    <SectionLink to={`/projects/${order.project_id}`} target="_blank" className="text-bambu-green hover:underline">
      {`${order.code} ${order.name}`}
    </SectionLink>
  );
  const asks = (taken: MergeTaken) => (
    <Aside>{t(taken.lines > 1 ? 'products.mergeProduct.asksTaken' : 'products.mergeProduct.asksTakenOne', { ...taken })}</Aside>
  );
  const orderRow = (order: MergeOrder) => (
    <>
      {orderLink(order)}
      {order.mode === 'parts'
        ? ` – ${t('products.mergeProduct.singleParts')}`
        : ` – ${move(order.before, order.after)} · ${pcs(order.quantity)}`}
      {order.plan_review && <Aside>{t('products.mergeProduct.planReview')}</Aside>}
      {order.asks_taken && asks(order.asks_taken)}
    </>
  );
  const orderRows = [
    ...(orders ?? []).map(orderRow),
    ...(shown.takes ?? []).map((order) => (
      <>
        {orderLink(order)}
        {asks(order.asks_taken)}
      </>
    )),
  ];

  const stockRows = [
    ...(stock ?? []).map((item) => `${item.code}: ${move(item.before, item.after)} · ${pcs(item.on_hand)}`),
    ...(shown.parts_stock ?? []).map((part) => `${part.name}: ${part.first} + ${pcs(part.second)}`),
  ];

  const ownSku = t('products.mergeProduct.ownSku');
  const skuRows = shown.skus.map(({ sku, before, after, reason }) =>
    after === null
      ? t('products.mergeProduct.skuGoes', { sku, reason: t(`products.mergeProduct.skuReason.${reason}`, { name: first.name }) })
      : `${sku}: ${move(before, after, ownSku)}`,
  );
  if (shown.reads_as) skuRows.push(t('products.mergeProduct.readsAs', { sku: shown.reads_as }));

  const names = (fields: string[]) => fields.map((name) => t(`products.mergeProduct.field.${name}`)).join(', ');
  const cardRows = [
    card.filled.length > 0 && t('products.mergeProduct.filled', { name: second.name, fields: names(card.filled) }),
    card.notes_added && t('products.mergeProduct.notesAdded'),
    card.attachments > 0 && t('products.mergeProduct.attachments', { count: card.attachments }),
    card.missing > 0 && t('products.mergeProduct.missing', { count: card.missing }),
    card.dropped.length > 0 && t('products.mergeProduct.dropped', { fields: names(card.dropped) }),
  ].filter((row): row is string => row !== false);
  const pairRows = shown.pairs.flatMap(({ part, filled, dropped }) => [
    ...(filled.length > 0 ? [t('products.mergeProduct.pairFilled', { part, name: second.name, fields: names(filled) })] : []),
    ...(dropped.length > 0 ? [t('products.mergeProduct.pairDropped', { part, name: second.name, fields: names(dropped) })] : []),
  ]);
  const fileRow = (['added', 'shared', 'folders'] as const)
    .filter((key) => files[key] > 0)
    .map((key) => t(`products.mergeProduct.files.${key}`, { count: files[key] }))
    .join(' · ');

  const differs = (one: MergeDifference) => {
    const where = one.where.map(({ group, options }) => `${group}: ${options.join(', ')}`).join(' · ');
    const { part, was, will } = one;
    const what =
      one.kind === 'closed'
        ? t('products.mergeProduct.differs.closed', { reason: reasonText(t, { code: one.reason ?? 'part_not_sliced', group: one.group, option: one.option, part }) })
        : one.kind === 'count'
          ? t(`products.mergeProduct.differs.${was === 0 ? 'added' : will === 0 ? 'gone' : 'count'}`, { part, was, will })
          : t(`products.mergeProduct.differs.${one.kind}`, { part, was, will, group: one.group, name: first.name });
    return where ? `${where} – ${what}` : what;
  };

  return (
    <section>
      <h3 className="mb-2 text-sm font-medium text-white">{t('products.mergeProduct.changes')}</h3>
      <dl className="space-y-3 text-sm">
        <Changes title={t('products.mergeProduct.about.orders')}>
          {orders === null ? (
            <p>{t(shown.orders_count > 0 ? 'products.mergeProduct.ordersHidden' : 'products.mergeProduct.noOrders', { count: shown.orders_count })}</p>
          ) : (
            <>
              {orders.length === 0 && <p>{t('products.mergeProduct.noOrders')}</p>}
              <Rows rows={orderRows} />
              {orders.length > 0 && <p className="mt-1 text-bambu-gray">{t('products.mergeProduct.ordersKeep')}</p>}
            </>
          )}
        </Changes>
        <Changes title={t('products.mergeProduct.about.stock')}>
          {stock === null && shown.stock_count > 0 ? (
            <p>{t('products.mergeProduct.stockHidden', { count: shown.stock_count })}</p>
          ) : stockRows.length === 0 ? (
            <p>{t('products.mergeProduct.noStock')}</p>
          ) : (
            <Rows rows={stockRows} />
          )}
        </Changes>
        {skuRows.length > 0 && (
          <Changes title={t('products.mergeProduct.about.skus')}>
            <Rows rows={skuRows} />
          </Changes>
        )}
        {fileRow && (
          <Changes title={t('products.mergeProduct.about.files')}>
            <p>{fileRow}</p>
          </Changes>
        )}
        {cardRows.length > 0 && (
          <Changes title={t('products.mergeProduct.about.card')}>
            <Rows rows={cardRows} />
          </Changes>
        )}
        {pairRows.length > 0 && (
          <Changes title={t('products.mergeProduct.about.pairs')}>
            <Rows rows={pairRows} />
          </Changes>
        )}
        {shown.differences.length > 0 && (
          <Changes title={t('products.mergeProduct.about.newOrders')}>
            <Rows rows={shown.differences.map(differs)} />
          </Changes>
        )}
      </dl>
    </section>
  );
}

function Changes({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="grid grid-cols-[minmax(0,1fr)_minmax(0,5fr)] gap-x-3 max-[761px]:grid-cols-1">
      <dt className="text-bambu-gray">{title}</dt>
      <dd className="min-w-0 break-words text-white">{children}</dd>
    </div>
  );
}

function Rows({ rows }: { rows: ReactNode[] }) {
  const { t } = useTranslation();
  const [isWhole, setIsWhole] = useState(false);
  return (
    <>
      <ul className="space-y-1">
        {(isWhole ? rows : rows.slice(0, SHOWN)).map((row, n) => <li key={n}>{row}</li>)}
      </ul>
      {!isWhole && rows.length > SHOWN && (
        <button type="button" onClick={() => setIsWhole(true)} className="mt-1 text-bambu-green hover:underline">
          {t('products.mergeProduct.showAll', { count: rows.length })}
        </button>
      )}
    </>
  );
}

const Aside = ({ children }: { children: ReactNode }) => <span className="block text-bambu-gray">{children}</span>;
