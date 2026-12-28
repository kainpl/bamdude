import { useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';

import { api } from '../../api/client';
import { Button } from '../Button';
import { ConfirmModal } from '../ConfirmModal';

/** Gives back what is not shipped of a take, after a confirmation. An order made of it stays. */
export function RefuseTake({ takeId, left, ordered = false }: { takeId: number; left: number; ordered?: boolean }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [asked, setAsked] = useState(false);
  const refuse = useMutation({
    mutationFn: () => api.drukarmyRefuse(takeId),
    onSuccess: () => setAsked(false),
    // Refused too: the take may be over already.
    onSettled: () => {
      for (const key of ['drukarmyOrder', 'drukarmyTakes', 'drukarmyRequests', 'drukarmyRequest']) {
        void queryClient.invalidateQueries({ queryKey: [key] });
      }
    },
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
          message={[t('drukarmyTake.refuseBody', { left }), ordered && t('drukarmyTake.refuseOrderStays')].filter(Boolean).join(' ')}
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
