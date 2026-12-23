import type { TFunction } from 'i18next';
import { useTranslation } from 'react-i18next';
import type { Printer, SystemInfo } from '../../api/client';
import { formatDateTime, type TimeFormat } from '../../utils/date';
import { serviceOfMember, type Attention, type AttentionItem } from './attention';
import { formatLongDuration } from './format';
import { InfoCard, InfoRow, InfoRows, StateDot, UsageBar } from './parts';
import type { InfoSection } from './sections';
import { SERVICE_KEYS } from './serviceKeys';

const NAMES_SHOWN = 8;

function describe(item: AttentionItem, t: TFunction): string {
  switch (item.id) {
    case 'broker': {
      const list = item.members
        .map((member) => {
          const service = serviceOfMember(member);
          return service ? t(`system.${SERVICE_KEYS[service]}.title`) : member;
        })
        .join(', ');
      return item.state === 'ready'
        ? t('system.attention.brokerBlocked', { list })
        : t('system.attention.brokerDown', { state: t(`system.workerBroker.states.${item.state}`), list });
    }
    case 'step':
      return t('system.attention.step');
    case 'slicers':
      return t('system.attention.slicers');
    case 'zigbee':
      return item.reason ? t('system.attention.zigbeeReason', { reason: item.reason }) : t('system.attention.zigbee');
    case 'printState':
      return t('system.attention.printState', { count: item.count });
    case 'findings':
      return t('system.attention.findings', { count: item.count, lastSeen: item.lastSeen.replace(/,\d+$/, '') });
    case 'disk':
      return t('system.attention.disk', { percent: Math.round(item.percent), free: item.free });
    case 'memory':
      return t('system.attention.memory', { percent: Math.round(item.percent) });
    default:
      return t('system.attention.service', {
        name: t(`system.${SERVICE_KEYS[item.id]}.title`),
        state: t(`system.${SERVICE_KEYS[item.id]}.states.${item.state}`),
      });
  }
}

/**
 * What a person has to look at. Green only when every source was read and nothing is wrong: a source that
 * could not be read is named instead. A printer without a connection is told apart from a problem – one
 * switched off for the night looks the same as one that lost its network.
 */
function AttentionCard({ attention, info, printers, onOpen }: {
  attention: Attention;
  info: SystemInfo | undefined;
  /** Every printer, for those who may read the list – only then can the absent ones be named. */
  printers: Printer[] | undefined;
  onOpen: (section: InfoSection) => void;
}) {
  const { t } = useTranslation();
  const { items, unchecked, pending } = attention;
  const link = (section: InfoSection) => (
    <button
      type="button"
      onClick={() => onOpen(section)}
      className="shrink-0 text-bambu-green hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-bambu-green"
    >
      {t(`system.tabs.${section}`)}
    </button>
  );
  const online = new Set(info?.printers.connected_list.map((printer) => printer.id));
  const absent = info && printers ? printers.filter((printer) => !online.has(printer.id)).map((printer) => printer.name) : [];
  const names = absent.slice(0, NAMES_SHOWN).join(', ') + (absent.length > NAMES_SHOWN ? ` +${absent.length - NAMES_SHOWN}` : '');
  return (
    <InfoCard
      title={items.length > 0 ? t('system.attention.title') : undefined}
      className={items.length > 0 ? 'border-amber-500/50' : ''}
    >
      <ul className="divide-y divide-bambu-dark-tertiary" data-testid="attention">
        {items.map((item) => (
          <li key={item.id} className="flex items-baseline justify-between gap-4 py-1.5 first:pt-0 last:pb-0">
            <StateDot tone={item.id === 'disk' || item.id === 'memory' ? 'bad' : 'warn'}>{describe(item, t)}</StateDot>
            {item.tab !== 'overview' && link(item.tab)}
          </li>
        ))}
        {unchecked.length > 0 && (
          <li className="py-1.5 first:pt-0 last:pb-0">
            <StateDot tone="idle">
              {t('system.attention.unchecked', {
                list: unchecked.map((source) => t(`system.attention.sources.${source}`)).join(', '),
              })}
            </StateDot>
          </li>
        )}
        {items.length === 0 && unchecked.length === 0 && (
          <li className="py-1.5 first:pt-0 last:pb-0">
            {pending
              ? <StateDot tone="idle">{t('system.attention.checking')}</StateDot>
              : <StateDot tone="ok">{t('system.attention.allGood')}</StateDot>}
          </li>
        )}
        {info && info.printers.total > 0 && (
          <li className="flex items-baseline justify-between gap-4 py-1.5 first:pt-0 last:pb-0">
            <StateDot tone={info.printers.connected >= info.printers.total ? 'ok' : 'idle'}>
              {t('system.connection', { connected: info.printers.connected, total: info.printers.total })}
              {names && <span className="text-bambu-gray">{' – '}{t('system.connectionMissing', { names })}</span>}
            </StateDot>
            {link('printers')}
          </li>
        )}
      </ul>
    </InfoCard>
  );
}

export function OverviewTab({ attention, info, printers, timeFormat, onOpen }: {
  attention: Attention;
  info: SystemInfo | undefined;
  printers: Printer[] | undefined;
  timeFormat: TimeFormat;
  onOpen: (section: InfoSection) => void;
}) {
  const { t, i18n } = useTranslation();
  const number = (value: number) => value.toLocaleString(i18n.language);
  return (
    <div className="space-y-4">
      <AttentionCard attention={attention} info={info} printers={printers} onOpen={onOpen} />
      {info && (
        <>
          <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
            <InfoCard title={t('system.app')}>
              <InfoRows>
                <InfoRow label={t('system.version')} value={`v${info.app.version}`} />
                <InfoRow label={t('system.uptime')} value={formatLongDuration(info.app.uptime_seconds, t)} />
                <InfoRow label={t('system.started')} value={info.app.started_at ? formatDateTime(info.app.started_at, timeFormat) : '–'} />
              </InfoRows>
            </InfoCard>
            <InfoCard title={t('system.server')}>
              <InfoRows>
                <InfoRow label={t('system.os')} value={`${info.system.platform} ${info.system.platform_release}`} />
                <InfoRow label={t('system.architecture')} value={info.system.architecture} />
                <InfoRow label={t('system.hostname')} value={info.system.hostname} />
                <InfoRow label={t('system.python')} value={info.system.python_version} />
                <InfoRow label={t('system.uptime')} value={formatLongDuration(info.system.uptime_seconds, t)} />
                <InfoRow label={t('system.started')} value={formatDateTime(info.system.boot_time, timeFormat)} />
              </InfoRows>
            </InfoCard>
            <InfoCard title={t('system.load')} className="md:col-span-2 xl:col-span-1">
              <div className="space-y-4">
                <UsageBar
                  label={t('system.cpu')}
                  value={`${info.cpu.percent}%`}
                  percent={info.cpu.percent}
                  // The physical cores are not always known (a container, some ARM boards): then the threads alone.
                  note={info.cpu.count
                    ? t('system.coresThreads', { cores: info.cpu.count, threads: info.cpu.count_logical })
                    : t('system.threads', { threads: info.cpu.count_logical })}
                />
                <UsageBar
                  label={t('system.memory')}
                  value={`${info.memory.used_formatted} / ${info.memory.total_formatted}`}
                  percent={info.memory.percent_used}
                  note={`${info.memory.available_formatted} ${t('system.available')}`}
                />
              </div>
            </InfoCard>
          </div>
          <InfoCard title={t('system.figures')}>
            <dl className="grid grid-cols-2 gap-x-4 gap-y-3 sm:grid-cols-3 lg:grid-cols-5">
              {([
                ['totalArchives', number(info.database.archives)],
                ['completed', number(info.database.archives_completed)],
                ['failed', number(info.database.archives_failed)],
                ['printing', number(info.database.archives_printing)],
                ['totalPrintTime', formatLongDuration(info.database.total_print_time_seconds, t)],
                ['printers', number(info.database.printers)],
                ['filaments', number(info.database.filaments)],
                ['projects', number(info.database.projects)],
                ['smartPlugs', number(info.database.smart_plugs)],
                ['totalFilament', t('units.kilograms', { value: number(info.database.total_filament_kg) }),
                  t('units.grams', { value: number(info.database.total_filament_grams) })],
              ] as [string, string, string?][]).map(([key, value, note]) => (
                <div key={key} className="min-w-0">
                  <dt className="text-xs text-bambu-gray">{t(`system.${key}`)}</dt>
                  <dd className="font-semibold text-white tabular-nums">
                    {value}
                    {note && <span className="block text-xs font-normal text-bambu-gray">{note}</span>}
                  </dd>
                </div>
              ))}
            </dl>
          </InfoCard>
        </>
      )}
    </div>
  );
}
