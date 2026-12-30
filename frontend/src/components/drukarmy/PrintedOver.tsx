import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Loader2 } from 'lucide-react';

import { api, type FulfilmentLineState } from '../../api/client';
import { invalidateOrderViews } from '../../utils/queryInvalidation';
import { Button } from '../Button';

/** Printed more than the line asks for: PrintArmy takes them too, once the order does. Nothing is issued
 *  beyond a line, here as in any order, so the line is raised first – where the new number is seen. */
export function PrintedOver({ orderId, line, onAdded }: {
  orderId: number;
  line: FulfilmentLineState;
  onAdded: (count: number) => void;
}) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const add = useMutation({
    mutationFn: (count: number) => api.updateOrderLine(orderId, line.line_id, { quantity: line.ordered + count }),
    onSuccess: (_, count) => onAdded(count),
    onSettled: () => invalidateOrderViews(queryClient, { orderId }),
  });
  return (
    <div className="mt-2 space-y-1 text-xs">
      <p className="text-bambu-gray-light">{t('drukarmyShip.over', { count: line.over })}</p>
      <Button type="button" size="sm" variant="secondary" onClick={() => add.mutate(line.over)} disabled={add.isPending}>
        {add.isPending && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
        {t('drukarmyShip.addOver', { count: line.over })}
      </Button>
      {add.error && <p role="alert" className="text-red-600 dark:text-red-400">{add.error.message}</p>}
    </div>
  );
}
