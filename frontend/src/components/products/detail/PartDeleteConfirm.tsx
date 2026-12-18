import { useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api } from '../../../api/client';
import { useAuth } from '../../../contexts/AuthContext';
import { useToast } from '../../../contexts/ToastContext';
import type { PartOrders, ProductPart } from '../../../api/client';
import { ActionConfirm } from '../../workshop/ActionConfirm';
import { deleteProductPart } from '../partMutations';

/**
 * Deleting a part of a product (spec part-delete-removes-from-orders). A saved order line's
 * kit is a document: the catalog delete alone leaves the part in every order that has it,
 * and no plate makes it any more. So the dialog reads which active orders still want the
 * part and offers to take it out of them – ticked by default for a person who may change
 * orders; the server does it through the line's one writer, a revision and a journal entry
 * per line. An order the removal cannot change (its line's stock has moved, or a parts line
 * holds this part alone) is named with why, and the removal is then not offered. When the
 * read failed the choice is still offered: the server reads the orders again behind its
 * locks, so the flag is safe to send whatever the dialog saw. A reader who may not see
 * orders gets the count, never the orders.
 */
export function PartDeleteConfirm({
  productId,
  part,
  beforeSend,
  onClose,
}: {
  productId: number;
  part: ProductPart;
  /** Before the request: where the focus goes when the row leaves (the caller's). */
  beforeSend: () => void;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { showToast } = useToast();
  const { hasPermission } = useAuth();
  const canUpdateOrders = hasPermission('orders:update');
  const [removeFromOrders, setRemoveFromOrders] = useState(true);
  const wanting = useQuery<PartOrders>({
    queryKey: ['product-part-orders', productId, part.id],
    queryFn: () => api.getProductPartOrders(productId, part.id),
    staleTime: 0,
  });
  const count = wanting.data?.count ?? 0;
  const orders = wanting.data?.orders ?? null;
  const blocked = orders?.some((order) => order.blocked) ?? false;
  const canRemove = canUpdateOrders && !blocked;
  const remove = canRemove && removeFromOrders;
  const hint = !canUpdateOrders
    ? 'products.partDelete.noOrdersRight'
    : blocked
      ? 'products.partDelete.blockedHint'
      : removeFromOrders
        ? 'products.partDelete.removeHint'
        : 'products.partDelete.keepHint';

  return (
    <ActionConfirm
      title={t('products.partDelete.title')}
      body={
        <div className="space-y-2 text-sm">
          {/* C09: what the server really does – the history goes; no write-off is recorded. */}
          <p>
            {t(part.kind === 'purchased' ? 'products.partDelete.bodyPurchased' : 'products.partDelete.body', {
              name: part.name,
            })}
          </p>
          {part.kind === 'printed' && (part.stock_balance ?? 0) > 0 && (
            <p>{t('products.partDelete.onShelf', { count: part.stock_balance ?? 0 })}</p>
          )}
          {wanting.isError && (
            <p className="text-amber-600 dark:text-amber-400">{t('products.partDelete.ordersUnknown')}</p>
          )}
          {(count > 0 || wanting.isError) && (
            <div className="space-y-2" data-testid="part-delete-orders">
              {count > 0 && (
                <p className="text-amber-600 dark:text-amber-400">
                  {t(orders ? 'products.partDelete.inOrders' : 'products.partDelete.inOrdersCount', { count })}
                </p>
              )}
              {orders && (
                <ul className="space-y-0.5 text-bambu-gray-light">
                  {orders.map((order) => (
                    <li key={order.project_id}>
                      {t('products.partDelete.orderRow', { code: order.code, name: order.name, count: order.quantity })}
                      {order.blocked && (
                        <span className="text-amber-600 dark:text-amber-400">
                          {' '}
                          {t(`products.partDelete.blocked.${order.blocked}`)}
                        </span>
                      )}
                    </li>
                  ))}
                </ul>
              )}
              <label className={`flex items-center gap-2 ${canRemove ? 'text-white' : 'text-bambu-gray'}`}>
                <input
                  type="checkbox"
                  className="accent-bambu-green"
                  checked={remove}
                  disabled={!canRemove}
                  onChange={(event) => setRemoveFromOrders(event.target.checked)}
                />
                {t('products.partDelete.removeFromOrders')}
              </label>
              <p className="text-xs text-bambu-gray">{t(hint)}</p>
            </div>
          )}
        </div>
      }
      primaryLabel={t('common.delete')}
      danger
      primaryDisabled={wanting.isPending}
      send={async () => {
        beforeSend();
        await deleteProductPart(queryClient, productId, part, remove);
        showToast(t('products.partDelete.deleted'));
      }}
      onClose={onClose}
    />
  );
}
