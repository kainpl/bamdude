import { useMutation, useQuery } from '@tanstack/react-query';
import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { api } from '../../api/client';
import { formatDateTime } from '../../utils/date';
import { Button } from '../Button';

export function ParcelDocuments({ reportId, waybill }: { reportId: number; waybill: string | null }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const list = useQuery({
    queryKey: ['parcelDocuments', reportId, waybill],
    enabled: open,
    gcTime: 0,
    retry: false,
    queryFn: () => api.parcelDocuments(reportId),
  });
  const save = useMutation({
    mutationFn: (number: string) => api.saveParcelSticker(reportId, number),
    onSuccess: () => list.refetch(),
    retry: false,
  });
  const download = useMutation({
    mutationFn: async (id: number) => {
      const pdf = await api.parcelDocument(reportId, id);
      const link = document.createElement('a');
      link.href = URL.createObjectURL(pdf);
      link.download = `parcel-${reportId}-${id}.pdf`;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(link.href), 30000);
    },
  });
  const current = list.data?.some((d) => d.current && d.kind === 'drukarmy');
  return (
    <div className="space-y-2 text-sm">
      <button type="button" aria-expanded={open} className="text-bambu-green underline" onClick={() => setOpen(!open)}>
        {t('drukarmyShip.documents')}
      </button>
      {open && (
        <div className="space-y-2" aria-busy={list.isFetching}>
          {list.data?.map((doc) => (
            <div key={doc.id} className="flex flex-wrap items-center gap-2">
              <span>{t('drukarmyShip.documentVersion', { number: doc.version })} · {formatDateTime(doc.created_at)}</span>
              {!doc.current && <span className="text-amber-700 dark:text-amber-400">{t('drukarmyShip.superseded')}</span>}
              <Button size="sm" variant="secondary" disabled={download.isPending} onClick={() => download.mutate(doc.id)}>
                {t('common.download')}
              </Button>
            </div>
          ))}
          {!list.data?.length && list.isSuccess && <p>{t('drukarmyShip.noDocuments')}</p>}
          {waybill && list.isSuccess && !current && (
            <Button size="sm" variant="secondary" disabled={save.isPending} onClick={() => save.mutate(waybill)}>
              {t('drukarmyShip.saveSticker')}
            </Button>
          )}
          {(list.isError || save.isError || download.isError) && <p role="alert">{t('drukarmyShip.stickerError')}</p>}
        </div>
      )}
    </div>
  );
}
