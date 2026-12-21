/**
 * Taking a part off a printer without putting another in its place: where it goes, chosen by the
 * person (nothing is chosen for them), and why it comes off — a removal always says why, and the
 * reason is a retired part's note.
 */
import { useState, type FormEvent } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Wrench } from 'lucide-react';
import { api, type SparePartInstallation } from '../../api/client';
import { useToast } from '../../contexts/ToastContext';
import { Button } from '../Button';
import { Modal } from '../Modal';
import { DOWNTIME_FIELD } from '../downtime/causes';
import { DestinationFields } from './DestinationFields';
import { destinationOut, destinationProblem, EMPTY_DESTINATION, type DestinationDraft } from './destination';

export function RemoveInstallationModal({
  installation,
  downtimeRecordId = null,
  onClose,
  onDone,
}: {
  installation: SparePartInstallation;
  downtimeRecordId?: number | null;
  onClose: () => void;
  onDone?: () => void;
}) {
  const { t } = useTranslation();
  const { showToast } = useToast();
  const queryClient = useQueryClient();
  const [destination, setDestination] = useState<DestinationDraft>(EMPTY_DESTINATION);
  const [reason, setReason] = useState('');
  const [error, setError] = useState<string | null>(null);

  const save = useMutation({
    mutationFn: () =>
      api.removeSparePartInstallation(installation.id, {
        destination: destinationOut(destination, reason),
        downtime_record_id: downtimeRecordId,
      }),
    onSuccess: (result) => {
      void queryClient.invalidateQueries({ queryKey: ['spare-parts'] });
      showToast(t('spareParts.remove.saved', { code: result.acts[0].code }), 'success');
      onDone?.();
      onClose();
    },
    onError: (e: Error) => setError(e.message),
  });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    const problem = destinationProblem(destination) ?? (reason.trim() ? null : 'spareParts.remove.reasonRequired');
    if (problem) {
      setError(t(problem));
      return;
    }
    setError(null);
    save.mutate();
  };

  const label = [installation.instance_code, installation.label].filter(Boolean).join(' · ');
  return (
    <Modal bodyClassName="p-4"
      title={t('spareParts.remove.title', { name: installation.item.name })}
      icon={<Wrench className="w-5 h-5 text-bambu-green" />}
      onClose={onClose}
      size="lg"
    >
      <form className="space-y-4" onSubmit={submit} noValidate>
        <p className="text-sm text-bambu-gray">
          {t('spareParts.remove.what', { part: label, printer: installation.printer_name })}
          {installation.place && <> · {installation.place}</>}
        </p>
        <DestinationFields
          idPrefix="remove"
          value={destination}
          onChange={setDestination}
          fromPrinterId={installation.printer_id}
          disabled={save.isPending}
        />
        <div className="space-y-1">
          <label htmlFor="remove-reason" className="block text-xs text-bambu-gray">{t('spareParts.remove.reason')}</label>
          <textarea
            id="remove-reason"
            rows={2}
            maxLength={500}
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            className={DOWNTIME_FIELD}
          />
        </div>
        {error && (
          <p role="alert" className="text-sm text-red-400">
            {error}
          </p>
        )}
        <div className="flex justify-end gap-2">
          <Button type="button" variant="secondary" onClick={onClose} disabled={save.isPending}>
            {t('common.cancel')}
          </Button>
          <Button type="submit" variant="danger" disabled={save.isPending}>
            {t('spareParts.remove.save')}
          </Button>
        </div>
      </form>
    </Modal>
  );
}
