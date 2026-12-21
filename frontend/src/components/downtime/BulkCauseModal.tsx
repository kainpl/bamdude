/**
 * One cause for the journal rows a person selected — those ids and no others;
 * the server takes all of them or none.
 */
import { useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Tags } from 'lucide-react';
import { api } from '../../api/client';
import { Modal } from '../Modal';
import { Button } from '../Button';
import { Select } from '../Select';
import { CauseOptions } from './CausePicker';
import { DOWNTIME_FIELD, useDowntimeCauses } from './causes';

interface Props {
  recordIds: number[];
  onClose: () => void;
  onDone: (updated: number) => void;
}

export function BulkCauseModal({ recordIds, onClose, onDone }: Props) {
  const { t } = useTranslation();
  // Only what every selected record may be given (its printer's models and Swap Mode).
  const { data: causes } = useDowntimeCauses({ recordIds });
  const [causeId, setCauseId] = useState('');
  const [description, setDescription] = useState('');
  const [error, setError] = useState<string | null>(null);

  const assign = useMutation({
    mutationFn: () => api.setDowntimeCauseBulk(recordIds, Number(causeId), description.trim() || null),
    onSuccess: (result) => onDone(result.updated),
    onError: (e: Error) => setError(e.message),
  });

  return (
    <Modal bodyClassName="p-4"
      title={t('downtime.bulk.title')}
      icon={<Tags className="w-5 h-5 text-bambu-green" />}
      onClose={onClose}
      closeDisabled={assign.isPending}
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={assign.isPending}>
            {t('common.cancel')}
          </Button>
          <Button onClick={() => assign.mutate()} disabled={!causeId || assign.isPending}>
            {t('downtime.bulk.assign')}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        <p className="text-sm text-bambu-gray">{t('downtime.bulk.intro', { count: recordIds.length })}</p>
        <div className="space-y-1">
          <label htmlFor="downtime-bulk-cause" className="block text-sm text-bambu-gray">{t('downtime.bulk.cause')}</label>
          <Select id="downtime-bulk-cause" size="md" className="w-full" value={causeId} onChange={(e) => setCauseId(e.target.value)}>
            <option value="">{t('downtime.bulk.choose')}</option>
            <CauseOptions causes={causes ?? []} />
          </Select>
        </div>
        <div className="space-y-1">
          <label htmlFor="downtime-bulk-description" className="block text-sm text-bambu-gray">{t('downtime.bulk.description')}</label>
          <textarea
            id="downtime-bulk-description"
            rows={3}
            maxLength={4000}
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            className={DOWNTIME_FIELD}
          />
          <p className="text-xs text-bambu-gray">{t('downtime.bulk.descriptionHint')}</p>
        </div>
        {error && <p role="alert" className="text-sm text-red-700 dark:text-red-400">{error}</p>}
      </div>
    </Modal>
  );
}
