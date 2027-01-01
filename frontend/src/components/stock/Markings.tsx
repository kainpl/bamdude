import { useTranslation } from 'react-i18next';
import { useQuery, useMutation } from '@tanstack/react-query';
import { api, type NpBooking } from '../../api/client';
import { Button } from '../Button';

export function Markings({ booking }: { booking: NpBooking }) {
  const { t } = useTranslation();
  const { issue_id: id, operation } = booking;
  const files = useQuery({ queryKey: ['np-markings', id, operation], queryFn: () => api.npMarkings(id), retry: false, gcTime: 0 });
  const save = useMutation({ retry: false, mutationFn: () => api.obtainMarkings(id, operation),
    onSuccess: () => void files.refetch() });
  const download = useMutation({
    retry: false,
    mutationFn: async (place: number) => {
      const blob = await api.marking(id, place);
      const link = document.createElement('a');
      link.href = URL.createObjectURL(blob);
      link.download = `marking-${id}-${place}.pdf`;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(link.href), 30000);
    },
  });
  return <div className="flex flex-wrap gap-2">
    {files.data?.length === 0 &&
      <Button type="button" size="sm" disabled={save.isPending} onClick={() => save.mutate()}>{t('npMark.save')}</Button>}
    {files.data?.map(doc => <Button key={doc.id} type="button" size="sm" variant="secondary"
      disabled={download.isPending} onClick={() => download.mutate(doc.place)}>
      {doc.place ? t('npMark.page', { place: doc.place }) : t('npMark.original')}
    </Button>)}
    {(files.isError || save.isError || download.isError) && <p role="alert">{t('npMark.failed')}</p>}
  </div>;
}
