/**
 * A person's marks on a wait: «not counted» (the wait stays in the list and counts nowhere) and a
 * note. The wait's bounds and reason are what BamDude saw; nobody edits them, and nothing deletes
 * a wait.
 */
import { useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Hourglass } from 'lucide-react';
import { api, type DowntimeWait } from '../../api/client';
import { Modal } from '../Modal';
import { Button } from '../Button';
import { DOWNTIME_FIELD } from './causes';

interface Props {
  wait: DowntimeWait;
  onClose: () => void;
}

export function WaitEditModal({ wait, onClose }: Props) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [notCounted, setNotCounted] = useState(wait.not_counted);
  const [note, setNote] = useState(wait.note ?? '');
  const [error, setError] = useState<string | null>(null);

  const save = useMutation({
    mutationFn: () => api.updateDowntimeWait(wait.id, { not_counted: notCounted, note: note.trim() || null }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['downtime', 'waits'] });
      void queryClient.invalidateQueries({ queryKey: ['downtime', 'waitStats'] });
      onClose();
    },
    onError: (e: Error) => setError(e.message),
  });

  return (
    <Modal bodyClassName="p-4"
      title={t('downtime.waits.editTitle', { printer: wait.printer_name })}
      icon={<Hourglass className="w-5 h-5 text-bambu-green" />}
      onClose={onClose}
      closeDisabled={save.isPending}
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={save.isPending}>
            {t('common.cancel')}
          </Button>
          <Button onClick={() => save.mutate()} disabled={save.isPending}>
            {t('common.save')}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        <div className="space-y-1">
          <label className="flex items-center gap-2 text-sm text-white">
            <input
              type="checkbox"
              checked={notCounted}
              onChange={(e) => setNotCounted(e.target.checked)}
              className="accent-bambu-green"
            />
            {t('downtime.waits.notCounted')}
          </label>
          <p className="text-xs text-bambu-gray">{t('downtime.waits.notCountedHint')}</p>
        </div>
        <div className="space-y-1">
          <label htmlFor="downtime-wait-note" className="block text-sm text-bambu-gray">{t('downtime.waits.note')}</label>
          <textarea
            id="downtime-wait-note"
            rows={3}
            maxLength={2000}
            value={note}
            onChange={(e) => setNote(e.target.value)}
            className={DOWNTIME_FIELD}
          />
        </div>
        {error && <p role="alert" className="text-sm text-red-700 dark:text-red-400">{error}</p>}
      </div>
    </Modal>
  );
}
