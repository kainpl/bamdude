/**
 * The printer's maintenance tasks, ticked done from the record. Each tick goes
 * through the one reset writer, as «Done» on the maintenance page, and is
 * recorded against the record — final: a reset is not taken back from here.
 * Tasks done in this record are listed and not offered again.
 */
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { CheckCircle2 } from 'lucide-react';
import { api, type DowntimeRecordDetail } from '../../api/client';
import { useToast } from '../../contexts/ToastContext';
import { formatDateTime, type DateFormat, type TimeFormat } from '../../utils/date';
import { Button } from '../Button';

interface Props {
  record: DowntimeRecordDetail;
  canEdit: boolean;
  timeFormat: TimeFormat;
  dateFormat: DateFormat;
  onChanged: (record: DowntimeRecordDetail) => void;
}

export function RecordTasks({ record, canEdit, timeFormat, dateFormat, onChanged }: Props) {
  const { t } = useTranslation();
  const { showToast } = useToast();
  const queryClient = useQueryClient();
  const [chosen, setChosen] = useState<number[]>([]);
  const printerId = record.printer_id;

  const { data: overview, isLoading } = useQuery({
    queryKey: ['maintenance-printer', printerId],
    queryFn: () => api.getPrinterMaintenance(printerId!),
    enabled: printerId != null,
  });

  const doneHere = new Set(record.tasks.map((task) => task.printer_maintenance_id).filter((id) => id != null));
  const offered = (overview?.maintenance_items ?? []).filter((item) => item.enabled && !doneHere.has(item.id));

  const mark = useMutation({
    mutationFn: (ids: number[]) => api.completeDowntimeTasks(record.id, ids),
    onSuccess: (next, ids) => {
      setChosen([]);
      onChanged(next);
      void queryClient.invalidateQueries({ queryKey: ['maintenance-printer', printerId] });
      void queryClient.invalidateQueries({ queryKey: ['maintenanceOverview'] });
      void queryClient.invalidateQueries({ queryKey: ['maintenanceSummary'] });
      void queryClient.invalidateQueries({ queryKey: ['maintenanceHistory'] });
      showToast(t('downtime.tasks.marked', { count: ids.length }), 'success');
    },
    onError: (e: Error) => showToast(e.message, 'error'),
  });

  const toggle = (id: number) => setChosen((list) => (list.includes(id) ? list.filter((x) => x !== id) : [...list, id]));

  return (
    <section className="space-y-3" data-testid="downtime-tasks">
      <h2 className="text-lg font-semibold text-white">{t('downtime.tasks.title')}</h2>
      {record.tasks.length > 0 && (
        <div className="space-y-1">
          <h3 className="text-xs font-medium uppercase tracking-wide text-bambu-gray">{t('downtime.tasks.doneHere')}</h3>
          <ul className="space-y-1 text-sm">
            {record.tasks.map((task) => (
              <li key={task.id} className="flex flex-wrap items-center gap-x-3 gap-y-1">
                <CheckCircle2 className="h-4 w-4 text-bambu-green" />
                <span className="text-white">{task.maintenance_type_name ?? '-'}</span>
                <span className="text-bambu-gray">{formatDateTime(task.performed_at, timeFormat, dateFormat)}</span>
                {task.performed_by_name && <span className="text-bambu-gray">{task.performed_by_name}</span>}
              </li>
            ))}
          </ul>
        </div>
      )}

      {printerId == null ? (
        <p className="text-sm text-bambu-gray">{t('downtime.tasks.noPrinter')}</p>
      ) : !canEdit ? null : isLoading ? (
        <p className="text-sm text-bambu-gray">{t('common.loading')}</p>
      ) : offered.length === 0 ? (
        record.tasks.length === 0 && <p className="text-sm text-bambu-gray">{t('downtime.tasks.none')}</p>
      ) : (
        <div className="space-y-2">
          <p className="text-sm text-bambu-gray">{t('downtime.tasks.intro')}</p>
          <ul className="space-y-1">
            {offered.map((item) => (
              <li key={item.id} className="flex items-center gap-2">
                <label className="flex items-center gap-2 text-sm text-white">
                  <input
                    type="checkbox"
                    checked={chosen.includes(item.id)}
                    onChange={() => toggle(item.id)}
                    disabled={mark.isPending}
                    className="accent-bambu-green"
                  />
                  {item.maintenance_type_name}
                </label>
                {item.is_due ? (
                  <span className="text-xs text-red-700 dark:text-red-400">{t('downtime.tasks.due')}</span>
                ) : item.is_warning ? (
                  <span className="text-xs text-amber-700 dark:text-amber-400">{t('downtime.tasks.warning')}</span>
                ) : null}
              </li>
            ))}
          </ul>
          <div className="flex flex-wrap items-center gap-3">
            <Button size="sm" onClick={() => mark.mutate(chosen)} disabled={chosen.length === 0 || mark.isPending}>
              {t('downtime.tasks.mark')}
            </Button>
            <span className="text-xs text-bambu-gray">{t('downtime.tasks.final')}</span>
          </div>
        </div>
      )}
    </section>
  );
}
