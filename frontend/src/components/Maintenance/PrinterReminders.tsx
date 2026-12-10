/**
 * The printer's own maintenance reminders on its expanded card: each one's text (the HMS
 * catalogue's) and the tasks it concerns by name, as the server names them. The printer owns a
 * reminder — it shows it until maintenance is confirmed on its screen — so nothing here clears it.
 * «Record the maintenance» (`maintenance:update`) opens a downtime record prefilled with the
 * printer, the planned cause and the reminder, then goes to the record, where the tasks are marked;
 * when the printer has an open record already, the reminder joins that one and the page goes there.
 * Nothing is asked of the server for a printer that reports no reminder.
 */
import { useState } from 'react';
import { useNavigate } from 'react-router';
import { useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { BellRing, FilePlus } from 'lucide-react';
import type { PrinterMaintenanceOverview, PrinterReminder } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { useToast } from '../../contexts/ToastContext';
import { Button } from '../Button';
import { ManualRecordModal, type ManualRecordInitial } from '../downtime/ManualRecordModal';
import { useDowntimeCauses } from '../downtime/causes';

/** The seeded cause a reminder's record is proposed with. */
const PLANNED_CAUSE_CODE = 'planned_maintenance';

export function PrinterReminders({ overview }: { overview: PrinterMaintenanceOverview }) {
  const reminders = overview.printer_reminders ?? [];
  if (reminders.length === 0) return null;
  return <ReminderList overview={overview} reminders={reminders} />;
}

function ReminderList({ overview, reminders }: { overview: PrinterMaintenanceOverview; reminders: PrinterReminder[] }) {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const { showToast } = useToast();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const canRecord = hasPermission('maintenance:update');
  const { data: causes } = useDowntimeCauses();
  const [initial, setInitial] = useState<ManualRecordInitial | null>(null);

  const names = new Map(overview.maintenance_items.map((item) => [item.id, item.maintenance_type_name]));
  const planned = (causes ?? []).find((cause) => cause.cause_code === PLANNED_CAUSE_CODE && !cause.is_archived);

  const record = (reminder: PrinterReminder) =>
    setInitial({
      printerId: overview.printer_id,
      printerName: overview.printer_name,
      causeId: planned?.id ?? null,
      description: reminder.text ?? reminder.code,
      reminderCode: reminder.code,
    });

  const goTo = (recordId: number) => {
    setInitial(null);
    void queryClient.invalidateQueries({ queryKey: ['downtime'] });
    navigate(`/maintenance/downtime/${recordId}`);
  };

  return (
    <section
      className="mt-4 space-y-2 rounded-lg border border-amber-500/30 bg-amber-500/5 p-3"
      data-testid={`printer-reminders-${overview.printer_id}`}
    >
      <h3 className="flex items-center gap-2 text-sm font-medium text-amber-700 dark:text-amber-300">
        <BellRing className="h-4 w-4" />
        {t('maintenance.reminders.title')}
      </h3>
      <ul className="space-y-2 text-sm">
        {reminders.map((reminder) => {
          const tasks = reminder.task_ids.map((id) => names.get(id)).filter((name): name is string => !!name);
          return (
            <li
              key={reminder.code}
              data-testid={`printer-reminder-${reminder.code}`}
              className="flex flex-wrap items-center gap-x-3 gap-y-1"
            >
              <div className="min-w-0 flex-1">
                <p className="text-white">{reminder.text ?? reminder.code}</p>
                <p className="text-xs text-bambu-gray">
                  {tasks.length > 0
                    ? t('maintenance.reminders.tasks', { names: tasks.join(', ') })
                    : t('maintenance.reminders.noTask')}
                  <span className="ml-2 font-mono">{reminder.code}</span>
                </p>
              </div>
              {canRecord && (
                <Button size="sm" variant="secondary" onClick={() => record(reminder)}>
                  <FilePlus className="h-4 w-4" />
                  {t('maintenance.reminders.record')}
                </Button>
              )}
            </li>
          );
        })}
      </ul>
      {initial && (
        <ManualRecordModal
          printers={[]}
          initial={initial}
          onClose={() => setInitial(null)}
          onCreated={(created) => {
            showToast(t('downtime.manual.created'), 'success');
            goTo(created.id);
          }}
          onAlreadyOpen={(recordId) => {
            showToast(t('maintenance.reminders.addedToOpen'), 'info');
            goTo(recordId);
          }}
        />
      )}
    </section>
  );
}
