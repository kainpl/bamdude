import { useEffect } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Loader2 } from 'lucide-react';

import { api, type DrukArmyOrder } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { useUiPreferences } from '../../hooks/useUiPreferences';
import { formatCalendarDate, formatRelativeTime } from '../../utils/date';
import { invalidateOrderViews } from '../../utils/queryInvalidation';
import { Button } from '../Button';
import { RefuseTake } from './RefuseTake';

type Press = 'here' | 'there' | 'prolong';

/**
 * How the take of an order stands at DrukArmy, and what a person decides of the two quantities. The page
 * of who took it asks DrukArmy, everybody else sees that reading. A take is corrected, shipped and given
 * back on DrukArmy's site as well, so every return to the page asks again. What is asked, of which
 * numbers and with which answers is the server's word.
 */
export function OrderTake({ orderId, active, block, canEdit, onOrderAction }: {
  orderId: number;
  /** The order is in work. */
  active: boolean;
  block: DrukArmyOrder;
  canEdit: boolean;
  onOrderAction: (action: 'cancel' | 'reopen') => void;
}) {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const { data: preferences } = useUiPreferences();
  const queryClient = useQueryClient();
  const { take } = block;
  const { ask } = take;
  const theirs = block.mine && hasPermission('drukarmy:auth') && take.connected;
  const asks = theirs && !block.sync_held;
  const keep = async (answer: DrukArmyOrder | null) => {
    // What was kept before must not come over what was just read.
    await queryClient.cancelQueries({ queryKey: ['drukarmyOrder', orderId] });
    queryClient.setQueryData(['drukarmyOrder', orderId], answer);
  };
  const live = useQuery({
    queryKey: ['drukarmyTakeState', orderId],
    queryFn: async () => {
      const answer = await api.drukarmyReadOrder(orderId);
      await keep(answer);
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
  const press = useMutation({
    mutationFn: (what: Press) =>
      what === 'prolong'
        ? api.drukarmyProlong(orderId)
        : api.drukarmyDecide(orderId, { side: what, ours: take.ours ?? 0, theirs: ask?.theirs ?? 0 }),
    onSuccess: keep,
    // Refused too: the numbers may be others by now.
    onSettled: () => invalidateOrderViews(queryClient),
  });

  const old = !live.isLoading && !live.isSuccess;
  // Nothing is done by an old reading while a new one is on its way.
  const busy = live.isFetching || press.isPending;
  const button = (label: string, run: () => void, pressed?: Press) => (
    <Button key={label} size="sm" variant="secondary" onClick={run} disabled={busy}>
      {press.isPending && pressed === press.variables && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
      {label}
    </Button>
  );
  const presses = (label: string, what: Press) => button(label, () => press.mutate(what), what);
  const keepLabel = ask?.why === 'closes' ? t('drukarmyOrder.close') : t(ask?.why === 'finished' ? 'drukarmyOrder.raise' : 'drukarmyOrder.keep', { quantity: take.ours });
  const adoptLabel = t(ask?.why === 'cancelled' ? 'drukarmyOrder.change' : 'drukarmyOrder.adopt', { quantity: ask?.adopt });
  const several = ask?.adopt === null && !['zero', 'nothing_left', 'reopen'].includes(ask.why);
  const warning = 'text-amber-700 dark:text-amber-400';
  return (
    <div className="space-y-2 text-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="min-w-0 text-white">
          {[
            t(`drukarmyOrder.take.${take.state}`, { defaultValue: take.state.replace(/_/g, ' ') }),
            t('drukarmyTake.reserved', { count: take.reserved }),
            t('drukarmyTake.printed', { count: take.printed }),
            t('drukarmyTake.shipped', { count: take.shipped }),
            take.correction !== 0 && t(take.correction > 0 ? 'drukarmyOrder.defective' : 'drukarmyOrder.shippedBefore', { quantity: Math.abs(take.correction) }),
          ].filter(Boolean).join(' · ')}
          {old && <span className="text-bambu-gray"> · {t('drukarmyOrder.asOf', { when: formatRelativeTime(take.read_at, 'system', t) })}</span>}
        </p>
        {theirs && take.can_refuse && <RefuseTake takeId={take.take_id} left={Math.max(0, take.reserved - take.shipped)} ordered />}
      </div>
      {live.error && <p className="text-xs text-bambu-gray">{live.error.message}</p>}
      {block.sync_held && <p className={warning}>{t('drukarmyOrder.held')}</p>}
      {!take.connected && (ask || (active && take.state !== 'cancelled')) && (
        <p className={warning}>
          {block.mine
            ? t('drukarmyOrder.unconnected.mine')
            : block.taken_by ? t('drukarmyOrder.unconnected.other', { name: block.taken_by }) : t('drukarmyOrder.unconnected.nobody')}
        </p>
      )}
      {take.trouble && take.trouble !== live.error?.message && <p className={warning}>{take.trouble}</p>}
      {take.sending !== null && (
        <p role="status" className="flex items-center gap-2 text-bambu-gray">
          <Loader2 className="w-3.5 h-3.5 animate-spin" />
          {t('drukarmyOrder.sending', { quantity: take.sending })}
        </p>
      )}
      {ask && !live.isLoading && (
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className={`min-w-0 flex-1 basis-60 space-y-1 ${warning}`}>
            <p>{ask.why === 'nothing_left' ? t('drukarmyOrder.nothingLeft') : t('drukarmyOrder.differs', { theirs: ask.theirs, ours: take.ours })}</p>
            {ask.why === 'closes' && !ask.keep && (
              <p>{block.mine ? t('drukarmyOrder.onlyRefuse.mine') : t('drukarmyOrder.onlyRefuse.other', { name: block.taken_by })}</p>
            )}
            {canEdit && ask.stays_closed && <p>{t('drukarmyOrder.staysClosed')}</p>}
            {canEdit && several && <p>{t('drukarmyOrder.severalLines')}</p>}
          </div>
          {canEdit && (
            <div className="flex flex-wrap gap-2">
              {take.connected && ask.keep && presses(keepLabel, 'here')}
              {take.connected && ask.adopt !== null && presses(adoptLabel, 'there')}
              {(ask.why === 'zero' || ask.why === 'nothing_left') && button(t('orders.confirm.cancelYes'), () => onOrderAction('cancel'))}
              {ask.why === 'reopen' && button(t('drukarmyOrder.reopen'), () => onOrderAction('reopen'))}
            </div>
          )}
        </div>
      )}
      {take.cancels_on && (
        <div className="flex flex-wrap items-center justify-between gap-2">
          <p className={`min-w-0 flex-1 basis-60 ${warning}`}>
            {t('drukarmyOrder.ends', { date: formatCalendarDate(take.cancels_on, { day: 'numeric', month: 'long' }, preferences?.date_format) })}
          </p>
          {canEdit && take.connected && presses(t('drukarmyOrder.prolong'), 'prolong')}
        </div>
      )}
      {press.error && <p role="alert" className="text-red-600 dark:text-red-400">{press.error.message}</p>}
    </div>
  );
}
