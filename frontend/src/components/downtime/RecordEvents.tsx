/**
 * What opened a record and what joined it, oldest first: the kind, the time,
 * an HMS code with its text, the print it stopped (a link to its archive) and
 * the camera frame an alert carried (a photo of the record).
 */
import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import { AlertTriangle, BellRing, Bot, CircleSlash, Unplug, Wrench } from 'lucide-react';
import { api, type DowntimeEvent, type DowntimeEventKind } from '../../api/client';
import { formatDateTime, type DateFormat, type TimeFormat } from '../../utils/date';
import { QueuedImg } from '../QueuedImg';

const ICONS: Record<DowntimeEventKind, typeof AlertTriangle> = {
  hms: AlertTriangle,
  print_failed: CircleSlash,
  ai_detection: Bot,
  maintenance_mode: Wrench,
  offline: Unplug,
  printer_reminder: BellRing,
};

interface Props {
  recordId: number;
  events: DowntimeEvent[];
  timeFormat: TimeFormat;
  dateFormat: DateFormat;
  onOpenPhoto: (photoId: number) => void;
}

export function RecordEvents({ recordId, events, timeFormat, dateFormat, onOpenPhoto }: Props) {
  const { t } = useTranslation();
  return (
    <section className="space-y-3" data-testid="downtime-events">
      <h2 className="text-lg font-semibold text-white">{t('downtime.events.title')}</h2>
      {events.length === 0 ? (
        <p className="text-sm text-bambu-gray">{t('downtime.events.none')}</p>
      ) : (
        <ol className="space-y-2">
          {events.map((event) => {
            const Icon = ICONS[event.kind] ?? AlertTriangle;
            const when = formatDateTime(event.occurred_at, timeFormat, dateFormat);
            return (
              <li key={event.id} className="flex gap-3 rounded-lg border border-bambu-dark-tertiary p-3">
                <Icon className="mt-0.5 h-4 w-4 shrink-0 text-amber-500" />
                <div className="min-w-0 flex-1 space-y-1 text-sm">
                  <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
                    <span className="font-medium text-white">{t(`downtime.kinds.${event.kind}`)}</span>
                    <span className="text-bambu-gray">{when}</span>
                    {event.hms_code && <span className="font-mono text-xs text-bambu-gray">{event.hms_code}</span>}
                  </div>
                  {event.hms_text && <p className="break-words text-bambu-gray">{event.hms_text}</p>}
                  {event.print_name && (
                    <p className="text-bambu-gray">
                      {t('downtime.events.print', { name: event.print_name })}
                      {event.archive_id != null && (
                        <>
                          {' · '}
                          <Link to={`/archives?highlight=${event.archive_id}`} className="text-bambu-green hover:underline">
                            {t('downtime.events.openPrint')}
                          </Link>
                        </>
                      )}
                    </p>
                  )}
                  {!event.print_name && event.archive_id != null && (
                    <Link to={`/archives?highlight=${event.archive_id}`} className="text-bambu-green hover:underline">
                      {t('downtime.events.openPrint')}
                    </Link>
                  )}
                  {event.detector && (
                    <p className="text-bambu-gray">
                      {t('downtime.events.detector', {
                        name: t(`downtime.events.detectors.${event.detector}`, { defaultValue: event.detector }),
                      })}
                    </p>
                  )}
                </div>
                {event.photo_id != null && (
                  <button
                    type="button"
                    onClick={() => onOpenPhoto(event.photo_id!)}
                    aria-label={t('downtime.events.frame', { time: when })}
                    className="h-16 w-16 shrink-0 overflow-hidden rounded-lg bg-bambu-dark focus:outline-none focus-visible:ring-2 focus-visible:ring-bambu-green"
                  >
                    <QueuedImg
                      src={api.getDowntimePhotoThumbnailUrl(recordId, event.photo_id)}
                      alt={t('downtime.events.frame', { time: when })}
                      draggable={false}
                      className="h-full w-full object-cover"
                    />
                  </button>
                )}
              </li>
            );
          })}
        </ol>
      )}
    </section>
  );
}
