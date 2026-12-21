/**
 * One part's history on printers, newest first, as the server lists it (`GET /installations` with
 * `current=false`): the printer and place, when it went on and came off, its hours there, and why
 * it came off. The codes BamDude writes read in the reader's language; a person's reason is shown
 * as typed. A printer outside the caller's printers is left out by the server.
 */
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { History } from 'lucide-react';
import { api, type SparePartInstallation } from '../../api/client';
import { useUiPreferences } from '../../hooks/useUiPreferences';
import { formatDateOnly } from '../../utils/date';
import { Modal } from '../Modal';
import { formatQuantity } from './stockFormat';

const CELL = 'px-3 py-2';

export function PartHistoryModal({ instance, onClose }: { instance: { id: number; code: string }; onClose: () => void }) {
  const { t } = useTranslation();
  const { data: settings } = useUiPreferences();
  const dateFormat = settings?.date_format || 'system';
  const query = { instance_id: instance.id, current: false };
  const { data, isLoading } = useQuery({
    queryKey: ['spare-parts', 'installations', query],
    queryFn: () => api.getSparePartInstallations(query),
  });
  const rows = data ?? [];

  const why = (row: SparePartInstallation) =>
    [row.removal_code ? t(`spareParts.history.removal.${row.removal_code}`) : null, row.removal_reason]
      .filter(Boolean)
      .join(' · ') || '–';

  return (
    <Modal bodyClassName="p-4"
      title={t('spareParts.history.title', { code: instance.code })}
      icon={<History className="w-5 h-5 text-bambu-green" />}
      onClose={onClose}
      size="3xl"
    >
      {isLoading ? (
        <p className="text-sm text-bambu-gray">{t('common.loading')}</p>
      ) : rows.length === 0 ? (
        <p className="text-sm text-bambu-gray">{t('spareParts.history.empty')}</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-bambu-dark-tertiary text-left text-bambu-gray">
                <th className={`${CELL} font-medium`}>{t('spareParts.history.printer')}</th>
                <th className={`${CELL} font-medium`}>{t('spareParts.history.place')}</th>
                <th className={`${CELL} font-medium`}>{t('spareParts.history.installed')}</th>
                <th className={`${CELL} font-medium`}>{t('spareParts.history.removed')}</th>
                <th className={`${CELL} font-medium text-right`}>{t('spareParts.history.hours')}</th>
                <th className={`${CELL} font-medium`}>{t('spareParts.history.why')}</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.id} data-testid={`installation-history-${row.id}`} className="border-b border-bambu-dark-tertiary/50">
                  <td className={`${CELL} text-white`}>{row.printer_name}</td>
                  <td className={`${CELL} text-bambu-gray`}>{row.place ?? '–'}</td>
                  <td className={`${CELL} text-bambu-gray`}>{formatDateOnly(row.installed_at, undefined, dateFormat)}</td>
                  <td className={`${CELL} text-bambu-gray`}>
                    {row.removed_at ? formatDateOnly(row.removed_at, undefined, dateFormat) : t('spareParts.history.onNow')}
                  </td>
                  <td className={`${CELL} text-right tabular-nums text-white`}>
                    {t('spareParts.itemPage.hoursValue', { hours: formatQuantity(row.hours_here) })}
                  </td>
                  <td className={`${CELL} text-bambu-gray`}>{why(row)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Modal>
  );
}
