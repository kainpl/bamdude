import { useTranslation } from 'react-i18next';
import type { DbHealth, LibraryStats, SystemInfo } from '../../api/client';
import { formatBytes } from './format';
import { Code, InfoCard, InfoRow, InfoRows, UsageBar } from './parts';

const TH = 'pb-1 font-medium';
const TD = 'py-1.5 text-right text-bambu-gray tabular-nums whitespace-nowrap pl-4';

export function DataTab({ info, dbHealth, dbFailed, libraryStats }: {
  info: SystemInfo | undefined;
  dbHealth: DbHealth | undefined;
  dbFailed: boolean;
  libraryStats: LibraryStats | undefined;
}) {
  const { t, i18n } = useTranslation();
  const number = (value: number) => value.toLocaleString(i18n.language);
  const engine = dbHealth
    ? [dbHealth.engine, dbHealth.version].filter(Boolean).join(' ')
    : info && [info.database.engine, info.database.version].filter(Boolean).join(' ');
  const postgres = dbHealth?.postgres;
  const sqlite = dbHealth?.sqlite;
  const instrumentation = dbHealth?.instrumentation;

  return (
    <div className="space-y-4">
      <div className="grid gap-4 md:grid-cols-2">
        {info && (
          <InfoCard title={t('system.disk')}>
            <UsageBar
              label={t('system.diskUsage')}
              value={`${info.storage.disk_used_formatted} / ${info.storage.disk_total_formatted}`}
              percent={info.storage.disk_percent_used}
              note={`${info.storage.disk_free_formatted} ${t('system.free')} (${(100 - info.storage.disk_percent_used).toFixed(1)}%)`}
            />
            <div className="mt-3 border-t border-bambu-dark-tertiary pt-1.5">
              <InfoRows>
                <InfoRow label={t('system.archiveStorage')} value={info.storage.archive_size_formatted} />
                {libraryStats && (
                  <InfoRow
                    label={t('system.fileManagerStorage')}
                    value={formatBytes(libraryStats.total_size_bytes)}
                    note={t('system.filesFolders', { files: number(libraryStats.total_files), folders: number(libraryStats.total_folders) })}
                  />
                )}
                <InfoRow label={t('system.databaseSize')} value={info.storage.database_size_formatted} />
              </InfoRows>
            </div>
          </InfoCard>
        )}
        {(engine || dbFailed) && (
          <InfoCard title={t('system.database')}>
            <InfoRows>
              {engine && (
                <InfoRow
                  label={t('system.databaseEngine')}
                  value={engine}
                  note={dbHealth && t(`system.dbMode.${dbHealth.mode}`, dbHealth.mode)}
                />
              )}
              {dbHealth?.pool && (
                <InfoRow
                  label={t('system.connectionPool')}
                  value={`${dbHealth.pool.checked_out ?? 0} / ${dbHealth.pool.current_size ?? 0}`}
                  note={t('system.poolOverflow', { n: dbHealth.pool.overflow ?? 0 })}
                />
              )}
              {postgres && (
                <InfoRow
                  label={t('system.cacheHitRatio')}
                  value={
                    <span className={postgres.cache_hit_ratio !== null && postgres.cache_hit_ratio < 0.9 ? 'text-amber-700 dark:text-amber-400' : ''}>
                      {postgres.cache_hit_ratio === null ? '–' : `${(postgres.cache_hit_ratio * 100).toFixed(1)}%`}
                    </span>
                  }
                  note={t('system.deadlocks', { n: postgres.deadlocks })}
                />
              )}
              {sqlite && (
                <InfoRow
                  label={t('system.journalMode')}
                  value={sqlite.journal_mode ?? '–'}
                  note={t('system.walSize', { size: formatBytes(sqlite.wal_bytes ?? 0) })}
                />
              )}
            </InfoRows>
            {dbFailed && <p role="alert" className="mt-2 text-amber-700 dark:text-amber-400">{t('system.databaseUnread')}</p>}
          </InfoCard>
        )}
      </div>

      {instrumentation && (
        <InfoCard title={t('system.slowestStatements')}>
          {instrumentation.slowest.length > 0 ? (
            <div className="overflow-x-auto">
              <table className="w-full">
                <thead>
                  <tr className="text-xs text-bambu-gray">
                    <th className={`${TH} text-left`}>{t('system.statement')}</th>
                    <th className={`${TH} pl-4 text-right`}>{t('system.calls')}</th>
                    <th className={`${TH} pl-4 text-right`}>{t('system.totalMs')}</th>
                    <th className={`${TH} pl-4 text-right`}>{t('system.meanMs')}</th>
                  </tr>
                </thead>
                <tbody>
                  {instrumentation.slowest.map((row, i) => (
                    <tr key={i} className="border-t border-bambu-dark-tertiary">
                      <td className="min-w-48 py-1.5"><Code>{row.statement}</Code></td>
                      <td className={TD}>{number(row.count)}</td>
                      <td className={TD}>{t('system.milliseconds', { value: number(Math.round(row.total_ms)) })}</td>
                      <td className={TD}>{t('system.milliseconds', { value: number(Math.round(row.mean_ms)) })}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            /* Never an empty table on its own: that would read as "no slow queries" rather than "nobody was
               counting". The code says why in the reader's language; one this page does not know keeps the
               server's own sentence. */
            <p className="text-bambu-gray">
              {instrumentation.reason_code
                ? t(`system.noStatements.${instrumentation.reason_code}`, { defaultValue: instrumentation.reason ?? '' })
                : (instrumentation.reason ?? t('system.noSlowStatements'))}
            </p>
          )}
        </InfoCard>
      )}

      {/* What PostgreSQL itself knows about where its space went. Absent on SQLite, where the file IS the database. */}
      {dbHealth?.largest_tables && dbHealth.largest_tables.length > 0 && (
        <InfoCard title={t('system.largestTables')}>
          <div className="overflow-x-auto">
            <table className="w-full">
              <thead>
                <tr className="text-xs text-bambu-gray">
                  <th className={`${TH} text-left`}>{t('system.table')}</th>
                  <th className={`${TH} pl-4 text-right`}>{t('system.tableSize')}</th>
                  <th className={`${TH} pl-4 text-right`}>{t('system.tableRows')}</th>
                  <th className={`${TH} pl-4 text-right`}>{t('system.tableScans')}</th>
                </tr>
              </thead>
              <tbody>
                {dbHealth.largest_tables.map((row) => {
                  const scan = dbHealth.scans?.find((s) => s.table === row.table);
                  return (
                    <tr key={row.table} className="border-t border-bambu-dark-tertiary">
                      <td className="py-1.5"><Code>{row.table}</Code></td>
                      <td className={TD}>{formatBytes(row.bytes)}</td>
                      <td className={TD}>{number(row.rows)}</td>
                      <td className={TD}>{scan ? `${number(scan.seq_scan)} / ${number(scan.idx_scan)}` : '–'}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <p className="mt-2 text-xs text-bambu-gray">{t('system.tableScansHint')}</p>
        </InfoCard>
      )}

      {dbHealth && dbHealth.probes_failed.length > 0 && (
        <p className="text-xs text-bambu-gray">{t('system.probesFailed', { list: dbHealth.probes_failed.join(', ') })}</p>
      )}
    </div>
  );
}
