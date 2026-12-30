import { useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';

import { api } from '../../api/client';
import { invalidateDrukarmyTakes } from '../../utils/queryInvalidation';
import { Button } from '../Button';
import { ConfirmModal } from '../ConfirmModal';

/** Gives back what is not shipped of a take, after a confirmation. An order made of it stays. */
export function RefuseTake({ takeId, left, onTheWay = 0, ordered = false }: {
  takeId: number;
  /** What goes back to the request. */
  left: number;
  /** What PrintArmy is yet to be told was shipped. */
  onTheWay?: number;
  ordered?: boolean;
}) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [asked, setAsked] = useState(false);
  const refuse = useMutation({
    mutationFn: () => api.drukarmyRefuse(takeId),
    onSuccess: () => setAsked(false),
    // Refused too: the take may be over already.
    onSettled: () => invalidateDrukarmyTakes(queryClient),
  });
  return (
    <>
      <Button size="sm" variant="secondary" onClick={() => { refuse.reset(); setAsked(true); }}>
        {t('drukarmyTake.refuse')}
      </Button>
      {asked && (
        <ConfirmModal
          variant="danger"
          title={t('drukarmyTake.refuseTitle')}
          message={[
            t('drukarmyTake.refuseBody', { left }),
            onTheWay > 0 && t('drukarmyTake.refuseOnTheWay', { count: onTheWay }),
            ordered && t('drukarmyTake.refuseOrderStays'),
          ].filter(Boolean).join(' ')}
          confirmText={t('drukarmyTake.refuse')}
          cancelText={t('drukarmyTake.refuseNo')}
          isLoading={refuse.isPending}
          onConfirm={() => refuse.mutate()}
          onCancel={() => setAsked(false)}
        >
          {refuse.error && <p role="alert" className="text-sm text-red-600 dark:text-red-400">{refuse.error.message}</p>}
        </ConfirmModal>
      )}
    </>
  );
}
