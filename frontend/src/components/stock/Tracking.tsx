import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { api, type NpBooking, type ParcelTracking } from '../../api/client';

export function Tracking({ booking }: { booking: NpBooking }) {
  const { t } = useTranslation();
  const { issue_id: id, operation } = booking;
  const cache = useQueryClient();
  const queryKey = ['np-tracking', id, operation];
  const [input, setInput] = useState<string | null>(null);
  const query = useQuery({queryKey,queryFn:() => api.parcelTracking(id),retry:false,gcTime:0,refetchInterval:60_000});
  const edit = useMutation({
    retry:false,
    mutationFn:(amount: string | null | undefined) => amount === undefined
      ? api.parcelTracking(id,true) : api.parcelExpense(id,operation,amount),
    onSuccess: (result:ParcelTracking, amount) => {
      cache.setQueryData(queryKey, result);
      if (amount !== undefined) setInput(null);
    },
  });
  const data=query.data;
  const amount = data?.sender_kopecks;
  return <div className="space-y-2 rounded-lg bg-bambu-dark p-3">
    <div className="flex flex-wrap items-center gap-2">
      {data?.tracking && <span>{data.tracking.status} · {new Date(data.tracking.checked_at).toLocaleString()}</span>}
      <button type="button" className="text-bambu-green" disabled={edit.isPending} onClick={() => edit.mutate(undefined)}>{t('tracking.check')}</button>
    </div>
    {data && <>
      {data.tracking?.carrier_kopecks != null && <p>{t('tracking.carrier')} · ₴{(data.tracking.carrier_kopecks/100).toFixed(2)}</p>}
      {data.estimated_uah != null && <p>{t('tracking.estimate')} ≈ ₴{data.estimated_uah}</p>}
      {data.payer && <p>{t('npOrigin.payer')} · {t(`npOrigin.${data.payer}`,{defaultValue:data.payer})}</p>}
      <div className="flex flex-wrap items-center gap-2">
        <label>{t('tracking.paid')} ₴ <input className="w-28 rounded border border-bambu-gray/40 bg-bambu-dark p-1" inputMode="decimal"
          placeholder="—" value={input ?? (amount == null ? '' : (amount/100).toFixed(2))}
          onChange={e => setInput(e.target.value.replace(',','.'))} /></label>
        <button type="button" className="text-bambu-green" disabled={input === null || edit.isPending || (!!input && !/^\d+(\.\d{1,2})?$/.test(input))}
          onClick={() => edit.mutate(input || null)}>{t('npOrigin.save')}</button>
      </div>
      <p className="text-xs text-bambu-gray">{t('tracking.unknown')}</p>
    </>}
    {(edit.isError || query.isError) && <p role="alert">{t('tracking.error')}</p>}
  </div>;
}
