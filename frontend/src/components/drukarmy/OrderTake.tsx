import { useEffect } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Loader2 } from 'lucide-react';

import { api, type DrukArmyOrder, type Order } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { formatRelativeTime } from '../../utils/date';
import { invalidateOrderViews } from '../../utils/queryInvalidation';
import { Button } from '../Button';
import { RefuseTake } from './RefuseTake';

/**
 * How the take of an order stands at DrukArmy. The page of who took it asks DrukArmy, everybody else
 * sees that reading. A take is corrected, shipped and given back on DrukArmy's site as well, so every
 * return to the page asks again, and when the order asks for another quantity this says so and offers
 * the change: nothing changes by itself.
 */
export function OrderTake({ order, block, canEdit, onOrderAction }: {
  order: Order;
  block: DrukArmyOrder;
  canEdit: boolean;
  onOrderAction: (action: 'cancel' | 'reopen') => void;
}) {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const queryClient = useQueryClient();
  const asks = block.mine && hasPermission('drukarmy:auth');
  const live = useQuery({
    queryKey: ['drukarmyTakeState', order.id],
    queryFn: async () => {
      const answer = await api.drukarmyReadOrder(order.id);
      // What was kept before must not come over what was just read.
      await queryClient.cancelQueries({ queryKey: ['drukarmyOrder', order.id] });
      queryClient.setQueryData(['drukarmyOrder', order.id], answer);
      return answer?.take ?? null;
    },
    enabled: asks,
    staleTime: 0,
    refetchOnWindowFocus: 'always',
    retry: false,
  });
  // The query itself sees only a tab that comes to the front, not a return from another window.
  const { refetch } = live;
  useEffect(() => {
    if (!asks) return;
    const again = () => void refetch({ cancelRefetch: false });
    window.addEventListener('focus', again);
    return () => window.removeEventListener('focus', again);
  }, [asks, refetch]);
  const { take } = block;
  // A person may split the take over several lines of the same thing.
  const line = order.lines.find(({ id }) => id === take.line_id);
  const lines = order.lines.filter((l) => line && l.product_id === line.product_id && l.config_key === line.config_key);
  const ours = lines.reduce((sum, { quantity }) => sum + quantity, 0);
  const issued = lines.reduce((sum, l) => sum + l.issued, 0);
  const active = order.status === 'active';
  const givenBack = take.state === 'cancelled';
  // What was issued of an order stays issued, whatever the recipient thought of it.
  const wanted = givenBack ? Math.max(take.wanted, issued) : take.wanted;
  // Once a shipment was rated, a smaller number is what the recipient found defective: DrukArmy takes
  // that off by itself, and whoever shipped owes nothing for it. Before that it is a person's correction.
  const settled = take.rated && !givenBack;
  const over = !live.isLoading && active && wanted === 0 && !settled;
  const fewer = active && wanted < ours && !settled;
  // A completed order made what it made: only more than that, and still to ship, is news.
  const more = wanted > ours && (active || (order.status === 'completed' && take.reserved > take.shipped));
  const differs = !live.isLoading && line !== undefined && wanted > 0 && (more || fewer);
  const change = useMutation({
    mutationFn: (lineId: number) => api.updateOrderLine(order.id, lineId, { quantity: wanted }),
    onSettled: () => invalidateOrderViews(queryClient),
  });
  const old = !live.isLoading && !live.isSuccess;
  const offer = !(over || differs) ? null
    : over ? { label: t('orders.confirm.cancelYes'), run: () => onOrderAction('cancel') }
    : !active ? { label: t('drukarmyOrder.reopen'), run: () => onOrderAction('reopen') }
    : lines.length === 1 ? { label: t('drukarmyOrder.change', { quantity: wanted }), run: () => change.mutate(lines[0].id) }
    : null; // which of the lines to change is the person's choice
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
            {over ? t('drukarmyOrder.nothingLeft') : t('drukarmyOrder.differs', { theirs: wanted, ours })}
          </p>
          {/* Nothing is done by an old reading while a new one is on its way. */}
          {canEdit && offer && (
            <Button size="sm" variant="secondary" onClick={offer.run} disabled={live.isFetching || change.isPending}>
              {change.isPending && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
              {offer.label}
            </Button>
          )}
        </div>
      )}
      {differs && change.error && <p role="alert" className="text-red-600 dark:text-red-400">{change.error.message}</p>}
    </div>
  );
}
