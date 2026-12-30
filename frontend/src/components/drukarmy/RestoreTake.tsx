import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Loader2 } from 'lucide-react';

import { api, type DrukArmyOrderTake } from '../../api/client';
import { invalidateOrderViews } from '../../utils/queryInvalidation';
import { Button } from '../Button';
import { keepOrderBlock } from './orderBlock';

/** Brings a cancelled take back with the order's quantity; what comes of it is said before the press. */
export function RestoreTake({ orderId, take, disabled = false }: { orderId: number; take: DrukArmyOrderTake; disabled?: boolean }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { restore, ours } = take;
  const press = useMutation({
    mutationFn: (shown: number) => api.drukarmyRestore(orderId, shown),
    onSuccess: (answer) => keepOrderBlock(queryClient, orderId, answer),
    // Refused too: the numbers may be others by now.
    onSettled: () => invalidateOrderViews(queryClient),
  });
  if (restore === null || ours === null) return null;
  return (
    <div className="space-y-1">
      {restore.then === 'closed' && <p className="text-bambu-gray-light">{t('drukarmyOrder.restoreClosed')}</p>}
      <Button type="button" size="sm" variant="secondary" onClick={() => press.mutate(ours)} disabled={disabled || press.isPending}>
        {press.isPending && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
        {t('drukarmyOrder.restore', { quantity: restore.quantity })}
      </Button>
      {press.error && <p role="alert" className="text-red-600 dark:text-red-400">{press.error.message}</p>}
    </div>
  );
}
