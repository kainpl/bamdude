/**
 * The parts on a printer now, in its maintenance block: the item, the part's code and label, its
 * place, when it went on, and its hours here and in total — the server's figures. With the stock's
 * write right a part is taken off, another put on, or one that was there before tracking recorded.
 * Below them, per group of parts that are not tracked one by one (belts, grease), the last repair
 * that took one for this printer — a reversed act is not one — opening its act.
 */
import { useState } from 'react';
import { Link } from 'react-router';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { History, Plus, Wrench } from 'lucide-react';
import { api, type SparePartInstallation } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { useUiPreferences } from '../../hooks/useUiPreferences';
import { formatDateOnly } from '../../utils/date';
import { Button } from '../Button';
import { BeforeTrackingModal } from './BeforeTrackingModal';
import { InstallModal } from './InstallModal';
import { RemoveInstallationModal } from './RemoveInstallationModal';
import { ActModal } from './ActModal';
import { formatQuantity } from './stockFormat';

export function InstalledParts({
  printerId,
  printerModel,
  totalHours,
}: {
  printerId: number;
  printerModel: string | null;
  totalHours: number | null;
}) {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const canWrite = hasPermission('spare_parts:update');
  const { data: settings } = useUiPreferences();
  const dateFormat = settings?.date_format || 'system';
  const [installing, setInstalling] = useState(false);
  const [beforeTracking, setBeforeTracking] = useState(false);
  const [removing, setRemoving] = useState<SparePartInstallation | null>(null);
  const [actId, setActId] = useState<number | null>(null);

  const query = { printer_id: printerId, current: true };
  const { data: installations, isLoading } = useQuery({
    queryKey: ['spare-parts', 'installations', query],
    queryFn: () => api.getSparePartInstallations(query),
  });
  const rows = installations ?? [];
  const { data: lastRepairs } = useQuery({
    queryKey: ['spare-parts', 'last-repairs', printerId],
    queryFn: () => api.getSparePartLastRepairs(printerId),
  });
  const repairs = lastRepairs?.items ?? [];

  return (
    <section className="space-y-2" data-testid={`installed-parts-${printerId}`}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-medium uppercase tracking-wide text-bambu-gray">{t('spareParts.installed.title')}</h3>
        {canWrite && (
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="secondary" onClick={() => setBeforeTracking(true)}>
              <History className="w-4 h-4" />
              {t('spareParts.installed.beforeTracking')}
            </Button>
            <Button size="sm" onClick={() => setInstalling(true)}>
              <Plus className="w-4 h-4" />
              {t('spareParts.installed.install')}
            </Button>
          </div>
        )}
      </div>
      {isLoading ? (
        <p className="text-sm text-bambu-gray">{t('common.loading')}</p>
      ) : rows.length === 0 ? (
        <p className="text-sm text-bambu-gray">{t('spareParts.installed.none')}</p>
      ) : (
        <ul className="divide-y divide-bambu-dark-tertiary/50 text-sm">
          {rows.map((row) => (
            <li key={row.id} data-testid={`installed-part-${row.id}`} className="flex flex-wrap items-center gap-x-3 gap-y-1 py-2">
              <Link to={`/maintenance/spare-parts/items/${row.item.id}`} className="text-white hover:text-bambu-green">
                {row.item.name}
              </Link>
              <span className="text-bambu-gray">
                {row.instance_code}
                {row.label && <> · {row.label}</>}
              </span>
              {row.place && <span className="text-bambu-gray">{row.place}</span>}
              <span className="text-xs text-bambu-gray">
                {t('spareParts.installed.since', { date: formatDateOnly(row.installed_at, undefined, dateFormat) })}
              </span>
              <span className="text-xs text-white tabular-nums">
                {t('spareParts.installed.hours', { here: formatQuantity(row.hours_here), total: formatQuantity(row.hours_total) })}
              </span>
              {canWrite && (
                <button
                  type="button"
                  onClick={() => setRemoving(row)}
                  aria-label={t('spareParts.installed.remove', { code: row.instance_code })}
                  data-hint={t('spareParts.installed.remove', { code: row.instance_code })}
                  className="ml-auto rounded p-1.5 text-bambu-gray transition-colors hover:bg-bambu-dark-tertiary hover:text-white"
                >
                  <Wrench className="w-4 h-4" />
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
      {repairs.length > 0 && (
        <div className="pt-2">
          <h4 className="text-xs font-medium uppercase tracking-wide text-bambu-gray">{t('spareParts.installed.lastReplaced')}</h4>
          <ul className="divide-y divide-bambu-dark-tertiary/50 text-sm">
            {repairs.map((repair) => (
              <li
                key={repair.group_id}
                data-testid={`last-repair-${repair.group_id}`}
                className="flex flex-wrap items-center gap-x-3 gap-y-1 py-2"
              >
                <span className="text-bambu-gray">{repair.group_name}</span>
                <Link to={`/maintenance/spare-parts/items/${repair.item_id}`} className="text-white hover:text-bambu-green">
                  {repair.item_name}
                </Link>
                <span className="text-xs text-bambu-gray">{formatDateOnly(repair.occurred_at, undefined, dateFormat)}</span>
                <span className="text-xs text-white tabular-nums">{`${formatQuantity(repair.quantity)} ${repair.unit}`}</span>
                <button
                  type="button"
                  onClick={() => setActId(repair.act_id)}
                  className="ml-auto font-mono text-xs text-bambu-green hover:underline"
                >
                  {repair.act_code}
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}

      {installing && <InstallModal printerId={printerId} printerModel={printerModel} onClose={() => setInstalling(false)} />}
      {beforeTracking && (
        <BeforeTrackingModal
          printerId={printerId}
          printerModel={printerModel}
          totalHours={totalHours}
          onClose={() => setBeforeTracking(false)}
        />
      )}
      {removing && <RemoveInstallationModal installation={removing} onClose={() => setRemoving(null)} />}
      {actId !== null && <ActModal actId={actId} onClose={() => setActId(null)} />}
    </section>
  );
}
