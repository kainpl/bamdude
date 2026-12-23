import { useTranslation } from 'react-i18next';

import type { DrukArmyRequest } from '../../api/client';

/** How far a request is: shipped, printed and not shipped yet, taken and not printed yet, left to take. */
export function RequestProgress({ request }: { request: DrukArmyRequest }) {
  const { t } = useTranslation();
  const total = Math.max(request.quantity ?? 0, request.reserved);
  if (total === 0) return null;
  const parts = [
    { key: 'shipped', count: request.shipped, color: 'bg-green-700 text-white/95' },
    { key: 'printed', count: request.printed - request.shipped, color: 'bg-sky-700 text-white/95' },
    { key: 'reserved', count: request.reserved - request.printed, color: 'bg-amber-700 text-white/95' },
    { key: 'left', count: total - request.reserved, color: 'bg-bambu-dark-tertiary text-white' },
  ].filter((part) => part.count > 0);
  return (
    <ul className="flex h-5 rounded overflow-hidden text-xs font-medium" aria-label={t('drukarmyRequests.progress.title')}>
      {parts.map(({ key, count, color }) => {
        const text = t(`drukarmyRequests.progress.${key}`, { count });
        return (
          <li
            key={key}
            className={`${color} flex items-center justify-center min-w-8`}
            style={{ flex: `${count} 1 0` }}
            data-hint={text}
            aria-label={text}
          >
            {count}
          </li>
        );
      })}
    </ul>
  );
}
