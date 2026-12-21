/**
 * A part that was on the printer before BamDude tracked it: no batch and no price, just the part
 * as it is — the day it went on, the printer's hours then (today's by default), the hours it had
 * worked before that, its place and the farm's own label. Today is sent as no moment: the server
 * takes its own now, so a computer whose clock runs ahead is not refused for a future date. Opened
 * for a serial the printer reports (`initialSerial`), the form starts with it.
 */
import { useState, type FormEvent } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { History } from 'lucide-react';
import { api, type SparePartItem } from '../../api/client';
import { useToast } from '../../contexts/ToastContext';
import { Button } from '../Button';
import { Modal } from '../Modal';
import { DOWNTIME_FIELD } from '../downtime/causes';
import { ItemPicker } from './ItemPicker';
import { dayMoment, todayValue } from './stockFormat';

const LABEL = 'block text-xs text-bambu-gray';

export function BeforeTrackingModal({
  printerId,
  printerModel,
  totalHours,
  initialSerial,
  onClose,
  onDone,
}: {
  printerId: number;
  printerModel: string | null;
  /** The printer's hours now: the default for its hours when the part went on. */
  totalHours: number | null;
  /** A serial the printer reports that the stock lacks: the accessory being entered. */
  initialSerial?: string;
  onClose: () => void;
  onDone?: () => void;
}) {
  const { t } = useTranslation();
  const { showToast } = useToast();
  const queryClient = useQueryClient();
  const [item, setItem] = useState<SparePartItem | null>(null);
  const [day, setDay] = useState(todayValue());
  const [hoursAt, setHoursAt] = useState(totalHours != null ? String(Number(totalHours.toFixed(1))) : '');
  const [prior, setPrior] = useState('0');
  const [place, setPlace] = useState('');
  const [label, setLabel] = useState('');
  const [serial, setSerial] = useState(initialSerial ?? '');
  const [error, setError] = useState<string | null>(null);

  const save = useMutation({
    mutationFn: () =>
      api.installSparePartBeforeTracking({
        printer_id: printerId,
        item_id: item!.id,
        installed_at: dayMoment(day),
        hours_at_install: hoursAt.trim() ? Number(hoursAt) : null,
        prior_hours: Number(prior) || 0,
        place: place.trim() || null,
        label: label.trim() || null,
        // An accessory is known by its serial: the printer reports it.
        serial: item!.kind !== 'part' ? serial.trim() || null : null,
      }),
    onSuccess: (result) => {
      void queryClient.invalidateQueries({ queryKey: ['spare-parts'] });
      showToast(t('spareParts.beforeTracking.saved', { code: result.acts[0].code }), 'success');
      onDone?.();
      onClose();
    },
    onError: (e: Error) => setError(e.message),
  });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    let problem: string | null = null;
    if (!item) problem = 'spareParts.install.chooseItem';
    else if (!item.installable) problem = 'spareParts.install.notInstallable';
    else if (!day) problem = 'spareParts.beforeTracking.dateRequired';
    else {
      const at = hoursAt.trim() ? Number(hoursAt) : 0;
      const before = prior.trim() ? Number(prior) : 0;
      if (!Number.isFinite(at) || at < 0 || !Number.isFinite(before) || before < 0) problem = 'spareParts.beforeTracking.hoursNotNegative';
    }
    if (problem) {
      setError(t(problem));
      return;
    }
    setError(null);
    save.mutate();
  };

  return (
    <Modal bodyClassName="p-4" title={t('spareParts.beforeTracking.title')} icon={<History className="w-5 h-5 text-bambu-green" />} onClose={onClose} size="lg">
      <form className="space-y-4" onSubmit={submit} noValidate>
        <p className="text-sm text-bambu-gray">{t('spareParts.beforeTracking.hint')}</p>
        <ItemPicker printerModel={printerModel} chosen={item} onChoose={setItem} disabled={save.isPending} />
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <div className="space-y-1">
            <label htmlFor="before-tracking-date" className={LABEL}>{t('spareParts.beforeTracking.date')}</label>
            <input id="before-tracking-date" type="date" value={day} max={todayValue()} onChange={(e) => setDay(e.target.value)} className={DOWNTIME_FIELD} />
          </div>
          <div className="space-y-1">
            <label htmlFor="before-tracking-hours" className={LABEL}>{t('spareParts.beforeTracking.hoursAt')}</label>
            <input id="before-tracking-hours" type="number" min={0} step="any" value={hoursAt} onChange={(e) => setHoursAt(e.target.value)} className={DOWNTIME_FIELD} />
          </div>
          <div className="space-y-1">
            <label htmlFor="before-tracking-prior" className={LABEL}>{t('spareParts.beforeTracking.prior')}</label>
            <input id="before-tracking-prior" type="number" min={0} step="any" value={prior} onChange={(e) => setPrior(e.target.value)} className={DOWNTIME_FIELD} />
          </div>
        </div>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <div className="space-y-1">
            <label htmlFor="before-tracking-place" className={LABEL}>{t('spareParts.install.place')}</label>
            <input id="before-tracking-place" type="text" maxLength={120} value={place} onChange={(e) => setPlace(e.target.value)} className={DOWNTIME_FIELD} />
          </div>
          <div className="space-y-1">
            <label htmlFor="before-tracking-label" className={LABEL}>{t('spareParts.itemPage.label')}</label>
            <input id="before-tracking-label" type="text" maxLength={64} value={label} onChange={(e) => setLabel(e.target.value)} className={DOWNTIME_FIELD} />
          </div>
          {(item ? item.kind !== 'part' : initialSerial != null) && (
            <div className="space-y-1">
              <label htmlFor="before-tracking-serial" className={LABEL}>{t('spareParts.beforeTracking.serial')}</label>
              <input id="before-tracking-serial" type="text" maxLength={64} value={serial} onChange={(e) => setSerial(e.target.value)} className={DOWNTIME_FIELD} />
            </div>
          )}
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
          <Button type="submit" disabled={save.isPending}>
            {t('spareParts.beforeTracking.save')}
          </Button>
        </div>
      </form>
    </Modal>
  );
}
