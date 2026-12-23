import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { Printer, SystemInfo } from '../../api/client';
import { Button } from '../Button';
import { ConnectionDiagnosticModal } from '../ConnectionDiagnostic';
import { LoadingBlock } from '../LoadingBlock';
import { InfoCard, StateDot, type Tone } from './parts';

interface Row {
  id: number;
  name: string;
  model: string | null;
  address: string | null;
  tone: Tone;
  state: string;
  /** Without a connection first, then those in maintenance, then the rest – each in the list's own order. */
  rank: number;
}

/**
 * Every printer with its connection, and the diagnostic beside it. Who may not read the printers list sees
 * the connected ones that the system figures carry – with no address and no diagnostic.
 */
export function PrintersTable({ info, printers, canDiagnose, loading, failed }: {
  info: SystemInfo | undefined;
  printers: Printer[] | undefined;
  canDiagnose: boolean;
  loading: boolean;
  /** The list this table is made of could not be read: an empty table must not say «no printers». */
  failed: boolean;
}) {
  const { t } = useTranslation();
  const [diagnosed, setDiagnosed] = useState<Row | null>(null);
  const word = (state: string) => t(`monitor.rawStates.${state}`, { defaultValue: state });
  const online = new Map(info?.printers.connected_list.map((printer) => [printer.id, printer.state]));

  const rows: Row[] = (printers
    ? printers.map((printer): Row => {
        const base = { id: printer.id, name: printer.name, model: printer.model, address: printer.ip_address };
        const state = online.get(printer.id);
        if (state !== undefined) return { ...base, tone: 'ok', state: word(state), rank: 2 };
        // The system figures did not come: nothing is known, which is not «offline».
        if (!info) return { ...base, tone: 'idle', state: t('printers.status.unknown'), rank: 2 };
        if (!printer.is_active) return { ...base, tone: 'idle', state: t('monitor.states.maintenance'), rank: 1 };
        return { ...base, tone: 'bad', state: t('printers.status.offline'), rank: 0 };
      })
    : (info?.printers.connected_list ?? []).map((printer): Row => ({
        id: printer.id, name: printer.name, model: printer.model, address: null, tone: 'ok', state: word(printer.state), rank: 2,
      }))
  ).sort((a, b) => a.rank - b.rank);

  const empty = !printers && info && info.printers.total > 0 ? t('system.noPrintersConnected') : t('diagnostic.noPrinters');
  return (
    <InfoCard
      title={t('diagnostic.sectionTitle')}
      aside={info && (
        <span className="text-bambu-gray">
          {t('system.connection', { connected: info.printers.connected, total: info.printers.total })}
        </span>
      )}
    >
      {canDiagnose && <p className="mb-3 text-xs text-bambu-gray">{t('diagnostic.sectionDescription')}</p>}
      {loading && rows.length === 0 ? (
        <LoadingBlock label={t('common.loading')} className="py-4 text-bambu-gray" />
      ) : rows.length === 0 && failed ? (
        <p role="alert" className="text-amber-700 dark:text-amber-400">{t('system.printersUnread')}</p>
      ) : rows.length === 0 ? (
        <p className="text-bambu-gray">{empty}</p>
      ) : (
        <table className="w-full">
          <thead>
            <tr className="text-left text-xs text-bambu-gray">
              <th className="pb-1 pr-3 font-medium">{t('system.printerColumns.name')}</th>
              <th className="hidden pb-1 pr-3 font-medium sm:table-cell">{t('system.printerColumns.model')}</th>
              {printers && <th className="hidden pb-1 pr-3 font-medium sm:table-cell">{t('system.printerColumns.address')}</th>}
              <th className="pb-1 pr-3 font-medium">{t('system.printerColumns.state')}</th>
              {canDiagnose && <th className="pb-1"><span className="sr-only">{t('common.actions')}</span></th>}
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.id} className="border-t border-bambu-dark-tertiary" data-testid="info-printer">
                <td className="py-1.5 pr-3 font-medium text-white [overflow-wrap:anywhere]">
                  {row.name}
                  {row.address && <span className="block whitespace-nowrap text-xs font-normal text-bambu-gray sm:hidden">{row.address}</span>}
                </td>
                <td className="hidden py-1.5 pr-3 text-bambu-gray sm:table-cell">{row.model ?? '–'}</td>
                {printers && <td className="hidden py-1.5 pr-3 text-bambu-gray tabular-nums sm:table-cell">{row.address ?? '–'}</td>}
                <td className="py-1.5 pr-3"><StateDot tone={row.tone}>{row.state}</StateDot></td>
                {canDiagnose && (
                  <td className="py-1.5 text-right">
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={() => setDiagnosed(row)}
                      aria-label={t('system.diagnoseNamed', { name: row.name })}
                    >
                      {t('system.diagnose')}
                    </Button>
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {diagnosed && (
        <ConnectionDiagnosticModal printerId={diagnosed.id} printerName={diagnosed.name} onClose={() => setDiagnosed(null)} />
      )}
    </InfoCard>
  );
}
