import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Loader2 } from 'lucide-react';

import { api, type DrukArmyOrderTake } from '../../api/client';
import { invalidateOrderViews } from '../../utils/queryInvalidation';
import { Button } from '../Button';
import { keepOrderBlock } from './orderBlock';

/** Closes the take of a completed order at what was shipped; how many go back to the request is said on the button. */
export function CloseTake({ orderId, take, disabled }: { orderId: number; take: DrukArmyOrderTake; disabled: boolean }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { reserved, shipped } = take;
  const press = useMutation({
    mutationFn: (shown: { reserved: number; shipped: number }) => api.drukarmyClose(orderId, shown),
    onSuccess: (answer) => keepOrderBlock(queryClient, orderId, answer),
    // Refused too: the numbers may be others by now.
    onSettled: () => invalidateOrderViews(queryClient),
  });
  return (
    <div className="space-y-1">
      <Button size="sm" variant="secondary" onClick={() => press.mutate({ reserved, shipped })} disabled={disabled || press.isPending}>
        {press.isPending && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
        {t('drukarmyOrder.closeLeft', { left: reserved - shipped })}
      </Button>
      {press.error && <p role="alert" className="text-red-600 dark:text-red-400">{press.error.message}</p>}
    </div>
  );
}
