import { useTranslation } from 'react-i18next';
import { Brush, CircleDot, Layers, MapPin, Ruler, Weight, Wrench } from 'lucide-react';
import type { ReactNode } from 'react';

import type { DrukArmyRequest } from '../../api/client';
import { formatCalendarDate, type DateFormat } from '../../utils/date';
import { formatWeight } from '../../utils/weight';
import { RequestProgress } from './RequestProgress';
import { RequestPicture } from './RequestPicture';
import { useLabels, useOptionWords, usePick, useSize } from './requestText';

const RED = 'bg-red-100 dark:bg-red-500/20 text-red-700 dark:text-red-400';
const ORANGE = 'bg-orange-100 dark:bg-orange-500/20 text-orange-700 dark:text-orange-400';
const GREEN = 'bg-green-100 dark:bg-green-500/20 text-green-700 dark:text-green-400';

/** A priority DrukArmy's people give by hand, beside the urgency the requester asked for. */
const HIGHLIGHT: Record<string, { border: string; badge: string }> = {
  green: { border: 'border-green-500', badge: GREEN },
  orange: { border: 'border-orange-500', badge: ORANGE },
  red: { border: 'border-red-500', badge: RED },
};

export function RequestBadges({ request }: { request: DrukArmyRequest }) {
  const { t } = useTranslation();
  const badge = 'px-2 py-0.5 rounded text-xs';
  const highlight = request.highlight ? HIGHLIGHT[request.highlight] : undefined;
  return (
    <>
      {highlight && <span className={`${badge} ${highlight.badge}`}>{t(`drukarmyRequests.highlights.${request.highlight}`)}</span>}
      {request.priority === 'urgent' && (
        <span className={`${badge} ${RED}`}>{t('drukarmyRequests.urgent')}</span>
      )}
      {request.priority === 'high' && (
        <span className={`${badge} ${ORANGE}`}>{t('drukarmyRequests.high')}</span>
      )}
      {request.for_experienced && (
        <span className={`${badge} bg-blue-100 dark:bg-blue-500/20 text-blue-700 dark:text-blue-400`}>{t('drukarmyRequests.experienced')}</span>
      )}
    </>
  );
}

/** The day DrukArmy would like it by: a guide, not a limit, so a day gone by is no alarm. */
export function RequestDeadline({ deadline, dateFormat }: { deadline: string; dateFormat: DateFormat }) {
  const { t } = useTranslation();
  return <span>{t('drukarmyRequests.deadline', { date: formatCalendarDate(deadline, undefined, dateFormat) })}</span>;
}

/** One request in the list; its picture and its name open the details. */
export function RequestCard({
  request,
  readAt,
  dateFormat,
  onOpen,
}: {
  request: DrukArmyRequest;
  readAt: number;
  dateFormat: DateFormat;
  onOpen: () => void;
}) {
  const { t } = useTranslation();
  const pick = usePick();
  const optionWords = useOptionWords();
  const label = useLabels();
  const size = useSize();
  const name = pick(request.name) ?? request.code ?? `#${request.id}`;
  const note = pick(request.note);
  const facts: { key: string; icon: ReactNode; text: string | null }[] = [
    { key: 'color', icon: <Brush className="w-3.5 h-3.5" />, text: request.colors.map(label.color).join(', ') },
    { key: 'nozzle', icon: <CircleDot className="w-3.5 h-3.5" />, text: request.nozzles.length > 0 ? t('drukarmyRequests.size', { size: request.nozzles.join(', ') }) : null },
    { key: 'material', icon: <Layers className="w-3.5 h-3.5" />, text: request.materials.join(', ') },
    { key: 'weight', icon: <Weight className="w-3.5 h-3.5" />, text: request.weight ? formatWeight(request.weight, t) : null },
    { key: 'dimensions', icon: <Ruler className="w-3.5 h-3.5" />, text: size(request) },
    { key: 'postProcessing', icon: <Wrench className="w-3.5 h-3.5" />, text: request.post_processing ? t('drukarmyRequests.facts.postProcessing') : null },
  ];
  const highlight = request.highlight ? HIGHLIGHT[request.highlight] : undefined;
  return (
    <article className={`flex flex-col rounded-lg border bg-bambu-dark-secondary overflow-hidden ${highlight?.border ?? 'border-bambu-dark-tertiary'}`}>
      <button type="button" onClick={onOpen} tabIndex={-1} aria-hidden="true" className="relative block w-full">
        <RequestPicture picture={request.picture} readAt={readAt} className="w-full h-44 object-cover" />
        <span className="absolute inset-x-2 bottom-2 flex justify-between text-xs text-white/90">
          <span className="px-1.5 py-0.5 rounded bg-black/60">{request.code}</span>
          <span className="px-1.5 py-0.5 rounded bg-black/60">#{request.id}</span>
        </span>
      </button>
      <div className="flex flex-col gap-2 p-3 flex-1">
        <h3>
          <button type="button" onClick={onOpen} className="text-left font-medium text-white hover:text-bambu-green break-words">
            {name}
          </button>
        </h3>
        {request.options.length > 0 && (
          <p className="text-xs text-bambu-gray break-words">
            {request.options.map((option) => optionWords(option).filter(Boolean).join(': ')).join(' · ')}
          </p>
        )}
        {note && <p className="text-xs text-bambu-gray line-clamp-2 break-words">{note}</p>}
        <div className="flex flex-wrap gap-1 empty:hidden">
          <RequestBadges request={request} />
        </div>
        <RequestProgress request={request} />
        <p className="flex flex-wrap justify-between gap-x-2 text-xs text-bambu-gray">
          {request.deadline && <RequestDeadline deadline={request.deadline} dateFormat={dateFormat} />}
          {request.quantity !== null && <span>{t('drukarmyRequests.total', { count: request.quantity })}</span>}
        </p>
        <dl className="grid grid-cols-2 gap-x-3 gap-y-1 text-xs text-white">
          {facts
            .filter((fact) => fact.text)
            .map(({ key, icon, text }) => (
              <div key={key} className={`flex items-start gap-1.5 min-w-0 ${key === 'dimensions' ? 'col-span-2' : ''}`} data-hint={t(`drukarmyRequests.facts.${key}`)}>
                <dt className="text-bambu-gray mt-px">
                  {icon}
                  <span className="sr-only">{t(`drukarmyRequests.facts.${key}`)}</span>
                </dt>
                <dd className="min-w-0 break-words">{text}</dd>
              </div>
            ))}
        </dl>
        <div className="mt-auto pt-2 border-t border-bambu-dark-tertiary text-xs text-bambu-gray space-y-1">
          {(request.locality || request.region) && (
            <p className="flex items-start gap-1.5">
              <MapPin className="w-3.5 h-3.5 mt-px shrink-0" />
              <span className="min-w-0 break-words">{[request.locality, request.region].filter(Boolean).join(', ')}</span>
            </p>
          )}
          {request.minimum !== null && (
            <p className="text-white">
              {request.weight
                ? t('drukarmyRequests.minimumWeight', { count: request.minimum, weight: formatWeight(request.weight * request.minimum, t) })
                : t('drukarmyRequests.minimum', { count: request.minimum })}
            </p>
          )}
        </div>
      </div>
    </article>
  );
}
