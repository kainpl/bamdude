/**
 * A person's own downtime record: open now (no end) or backdated (with one).
 *
 * A printer with a record already open takes only a closed one beside it; the
 * server answers 409 `record_already_open` with that record's id, and the
 * caller opens it instead — the person most likely meant to edit it.
 *
 * Opened from the printer's own maintenance reminder it comes prefilled (`initial`): the printer
 * fixed, the cause and the description proposed, and the reminder's code sent — the server makes
 * it the record's first event, or refuses once the printer no longer asks.
 */
import { useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { FilePlus } from 'lucide-react';
import { api, ApiError, type DowntimeRecordDetail, type Printer } from '../../api/client';
import { comparePrinterNames } from '../../utils/printerLabel';
import { toDateTimeLocalValue } from '../../utils/date';
import { Modal } from '../Modal';
import { Button } from '../Button';
import { Select } from '../Select';
import { CauseOptions } from './CausePicker';
import { DOWNTIME_FIELD, useDowntimeCauses } from './causes';

/** What a reminder proposes: its printer (fixed), the planned cause, its text and its code. */
export interface ManualRecordInitial {
  printerId: number;
  printerName: string;
  causeId: number | null;
  description: string;
  reminderCode: string;
}

interface Props {
  printers: Printer[];
  initial?: ManualRecordInitial;
  onClose: () => void;
  onCreated: (record: DowntimeRecordDetail) => void;
  onAlreadyOpen: (recordId: number) => void;
}

export function ManualRecordModal({ printers, initial, onClose, onCreated, onAlreadyOpen }: Props) {
  const { t } = useTranslation();
  const [printerId, setPrinterId] = useState(initial ? String(initial.printerId) : '');
  // The causes the chosen printer is offered (all of them before one is chosen).
  const { data: causes } = useDowntimeCauses(printerId ? { printerId: Number(printerId) } : undefined);
  const [start, setStart] = useState(() => toDateTimeLocalValue(new Date()));
  const [end, setEnd] = useState('');
  const [causeId, setCauseId] = useState(initial?.causeId != null ? String(initial.causeId) : '');
  const [description, setDescription] = useState(initial?.description ?? '');
  const [error, setError] = useState<string | null>(null);
  // Another printer may not be offered the cause picked for the first one.
  if (causeId && causes && !causes.some((cause) => String(cause.id) === causeId)) setCauseId('');

  const create = useMutation({
    mutationFn: () =>
      api.createDowntimeRecord({
        printer_id: Number(printerId),
        started_at: new Date(start).toISOString(),
        ended_at: end ? new Date(end).toISOString() : null,
        cause_id: causeId ? Number(causeId) : null,
        description: description.trim() || null,
        ...(initial ? { reminder_code: initial.reminderCode } : {}),
      }),
    onSuccess: onCreated,
    onError: (e: Error) => {
      if (e instanceof ApiError && e.code === 'record_already_open' && e.recordId) {
        onAlreadyOpen(e.recordId);
        return;
      }
      setError(e.message);
    },
  });

  const submit = () => {
    if (end && new Date(end) < new Date(start)) {
      setError(t('downtime.record.endBeforeStart'));
      return;
    }
    setError(null);
    create.mutate();
  };

  const sorted = [...printers].filter((p) => !p.archived).sort((a, b) => comparePrinterNames(a.name, b.name));

  return (
    <Modal bodyClassName="p-4"
      title={t('downtime.manual.title')}
      icon={<FilePlus className="w-5 h-5 text-bambu-green" />}
      onClose={onClose}
      closeDisabled={create.isPending}
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={create.isPending}>
            {t('common.cancel')}
          </Button>
          <Button onClick={submit} disabled={!printerId || !start || create.isPending}>
            {t('downtime.manual.create')}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        <div className="space-y-1">
          {initial ? (
            <>
              <p className="block text-sm text-bambu-gray">{t('downtime.manual.printer')}</p>
              <p className="text-sm text-white">{initial.printerName}</p>
            </>
          ) : (
            <>
              <label htmlFor="downtime-manual-printer" className="block text-sm text-bambu-gray">{t('downtime.manual.printer')}</label>
              <Select id="downtime-manual-printer" size="md" className="w-full" value={printerId} onChange={(e) => setPrinterId(e.target.value)}>
                <option value="">{t('downtime.manual.choosePrinter')}</option>
                {sorted.map((printer) => (
                  <option key={printer.id} value={printer.id}>{printer.name}</option>
                ))}
              </Select>
            </>
          )}
        </div>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <div className="space-y-1">
            <label htmlFor="downtime-manual-start" className="block text-sm text-bambu-gray">{t('downtime.manual.start')}</label>
            <input id="downtime-manual-start" type="datetime-local" value={start} onChange={(e) => setStart(e.target.value)} className={DOWNTIME_FIELD} />
          </div>
          <div className="space-y-1">
            <label htmlFor="downtime-manual-end" className="block text-sm text-bambu-gray">{t('downtime.manual.end')}</label>
            <input id="downtime-manual-end" type="datetime-local" value={end} onChange={(e) => setEnd(e.target.value)} className={DOWNTIME_FIELD} />
          </div>
        </div>
        <p className="text-xs text-bambu-gray">{t('downtime.manual.endHint')}</p>
        <div className="space-y-1">
          <label htmlFor="downtime-manual-cause" className="block text-sm text-bambu-gray">{t('downtime.manual.cause')}</label>
          <Select id="downtime-manual-cause" size="md" className="w-full" value={causeId} onChange={(e) => setCauseId(e.target.value)}>
            <option value="">{t('downtime.manual.noCause')}</option>
            <CauseOptions causes={causes ?? []} />
          </Select>
        </div>
        <div className="space-y-1">
          <label htmlFor="downtime-manual-description" className="block text-sm text-bambu-gray">{t('downtime.manual.description')}</label>
          <textarea
            id="downtime-manual-description"
            rows={3}
            maxLength={4000}
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            className={DOWNTIME_FIELD}
          />
        </div>
        {error && <p role="alert" className="text-sm text-red-700 dark:text-red-400">{error}</p>}
      </div>
    </Modal>
  );
}
