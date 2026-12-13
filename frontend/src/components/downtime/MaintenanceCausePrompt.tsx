/**
 * After a person puts a printer into maintenance mode from its card, the
 * record that opened is asked for its cause. «Skip» leaves it without one —
 * the journal still counts it, and the menu's badge points to it.
 *
 * The record is looked up, not assumed: the printer may have had an open
 * record already (maintenance mode joins it), and with no open record (the
 * module switched off meanwhile) there is nothing to ask and the prompt
 * closes by itself.
 */
import { useEffect } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api } from '../../api/client';
import { useToast } from '../../contexts/ToastContext';
import { CausePicker } from './CausePicker';

interface Props {
  printerId: number;
  printerName: string;
  onClose: () => void;
}

export function MaintenanceCausePrompt({ printerId, printerName, onClose }: Props) {
  const { t } = useTranslation();
  const { showToast } = useToast();
  const queryClient = useQueryClient();

  const { data: open, isSuccess } = useQuery({
    queryKey: ['downtime', 'records', { printer_id: printerId, state: 'open', limit: 1 }],
    queryFn: () => api.getDowntimeRecords({ printer_id: printerId, state: 'open', limit: 1 }),
    staleTime: 0,
  });
  const record = open?.items[0] ?? null;

  useEffect(() => {
    if (isSuccess && record === null) onClose();
  }, [isSuccess, record, onClose]);

  const save = useMutation({
    mutationFn: (causeId: number) => api.updateDowntimeRecord(record!.id, { cause_id: causeId }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['downtime'] });
      showToast(t('downtime.picker.saved'), 'success');
      onClose();
    },
    onError: (error: Error) => showToast(error.message, 'error'),
  });

  if (!record) return null;
  return (
    <CausePicker
      title={t('downtime.picker.title', { name: printerName })}
      scope={{ recordIds: [record.id] }}
      intro={t('downtime.picker.intro')}
      currentId={record.cause_id}
      busy={save.isPending}
      dismissLabel={t('downtime.picker.skip')}
      onPick={(causeId) => save.mutate(causeId)}
      onDismiss={onClose}
    />
  );
}
