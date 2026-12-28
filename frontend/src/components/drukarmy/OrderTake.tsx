import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Loader2 } from 'lucide-react';

import { api, type DrukArmyOrder, type Order } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { formatRelativeTime } from '../../utils/date';
import { invalidateOrderViews } from '../../utils/queryInvalidation';
import { Button } from '../Button';
import { RefuseTake } from './RefuseTake';

/** Coming back to the page asks DrukArmy again, but not at every glance. */
const FRESH_MS = 30_000;

/**
 * How the take of an order stands at DrukArmy. The page of who took it asks DrukArmy, everybody else
 * sees that reading. A take is corrected, shipped and given back on DrukArmy's site as well, so when
 * the order asks for another quantity this says so and offers the change: nothing changes by itself.
 */
export function OrderTake({ order, block, canEdit, onCancelOrder }: {
  order: Order;
  block: DrukArmyOrder;
  canEdit: boolean;
  onCancelOrder: () => void;
}) {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const queryClient = useQueryClient();
  const asks = block.mine && hasPermission('drukarmy:auth');
  const live = useQuery({
    queryKey: ['drukarmyTakeState', order.id],
    queryFn: async () => {
      const answer = await api.drukarmyReadOrder(order.id);
      queryClient.setQueryData(['drukarmyOrder', order.id], answer);
      return answer?.take ?? null;
    },
    enabled: asks,
    staleTime: FRESH_MS,
    retry: false,
  });
  const { take } = block;
  const line = order.lines.find(({ id }) => id === take.line_id);
  const change = useMutation({
    mutationFn: (lineId: number) => api.updateOrderLine(order.id, lineId, { quantity: take.wanted }),
    onSettled: () => invalidateOrderViews(queryClient),
  });

  // Nothing is offered by an old reading while a new one is on its way.
  const open = order.status === 'active' && !live.isLoading;
  const over = open && take.wanted === 0;
  const differs = open && take.wanted > 0 && line !== undefined && line.quantity !== take.wanted;
  const old = !live.isLoading && !live.isSuccess;
  return (
    <div className="space-y-2 text-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="min-w-0 text-white">
          {[
            t(`drukarmyOrder.take.${take.state}`, { defaultValue: take.state.replace(/_/g, ' ') }),
            t('drukarmyTake.reserved', { count: take.reserved }),
            t('drukarmyTake.printed', { count: take.printed }),
            t('drukarmyTake.shipped', { count: take.shipped }),
          ].join(' · ')}
          {old && <span className="text-bambu-gray"> · {t('drukarmyOrder.asOf', { when: formatRelativeTime(take.read_at, 'system', t) })}</span>}
        </p>
        {asks && take.can_refuse && <RefuseTake takeId={take.take_id} left={Math.max(0, take.reserved - take.shipped)} ordered />}
      </div>
      {live.error && <p className="text-xs text-bambu-gray">{live.error.message}</p>}
      {(over || differs) && (
        <div className="flex flex-wrap items-center justify-between gap-2">
          <p className="min-w-0 flex-1 basis-60 text-amber-700 dark:text-amber-400">
            {over ? t('drukarmyOrder.nothingLeft') : t('drukarmyOrder.differs', { theirs: take.wanted, ours: line?.quantity })}
            {/* A take that was given back says itself why it is smaller. */}
            {differs && take.wanted < line.quantity && take.shipped > 0 && take.state !== 'cancelled' && (
              <> {t('drukarmyOrder.maybeDefective')}</>
            )}
          </p>
          {canEdit && over && (
            <Button size="sm" variant="secondary" onClick={onCancelOrder}>{t('orders.confirm.cancelYes')}</Button>
          )}
          {canEdit && differs && (
            <Button size="sm" variant="secondary" onClick={() => change.mutate(line.id)} disabled={change.isPending}>
              {change.isPending && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
              {t('drukarmyOrder.change', { quantity: take.wanted })}
            </Button>
          )}
        </div>
      )}
      {differs && change.error && <p role="alert" className="text-red-600 dark:text-red-400">{change.error.message}</p>}
    </div>
  );
}
