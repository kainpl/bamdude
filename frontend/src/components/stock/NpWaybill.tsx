import { newOperationId } from '../../utils/swapCompatibility';
import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { api } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { ParcelProfiles } from './ParcelProfiles';
import { Tracking } from './Tracking';
import { Markings } from './Markings';
import { Button } from '../Button';

export function NpWaybill({ id, waybill }: { id: number; waybill: string | null }) {
  const { user } = useAuth();
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [number, setNumber] = useState(waybill ?? '');
  const client = useQueryClient();
  const queryKey = ['np-booking', user?.id, id];
  const query = useQuery({ queryKey, enabled: open && !!user, retry: false, gcTime: 0, queryFn: () => api.npBooking(id) });
  const link = useMutation({
    retry: false,
    mutationFn: () => api.npAttach(id, query.data?.operation ?? newOperationId(), number),
    onSuccess: data => {
      client.setQueryData(queryKey, data);
      void client.invalidateQueries({ queryKey: ['dispatch-note', id] });
      void client.invalidateQueries({ queryKey: ['dispatch-notes'] });
    },
    onError: () => void query.refetch(),
  });
  if (!user) return null;
  return (
    <>
    {(query.data?.waybill || waybill) && <ParcelProfiles id={id} waybill={query.data?.waybill || waybill || ''} />}
    <details className="my-2 space-y-2 text-sm" onToggle={e => setOpen(e.currentTarget.open)}>
      <summary className="cursor-pointer font-medium">{t('npBill.title')}</summary>
      {query.data?.needs_check && <p role="alert">{t('npBill.unknown')}</p>}
      {query.data?.waybill ? <><p>{t('npBill.linked', { number: query.data.waybill, places: query.data.places })}</p><Tracking booking={query.data} /><Markings booking={query.data} /></> :
        query.isSuccess && <div className="flex flex-wrap items-center gap-2">
          <input className="rounded border border-bambu-gray/40 bg-bambu-dark p-2 text-white" inputMode="numeric"
            aria-label={t('npBill.number')} maxLength={14} value={number} onChange={e => setNumber(e.target.value.trim())} />
          <Button type="button" size="sm" variant="secondary" disabled={link.isPending || !/^[0-9]{14}$/.test(number)}
            onClick={() => link.mutate()}>{t('npBill.attach')}</Button>
        </div>}
      {(query.isError || link.isError) && <p role="alert">{t('npBill.error')}</p>}
    </details>
    </>
  );
}
