import { useTranslation } from 'react-i18next';

import { DrukarmyIcon } from '../BrandIcons';

/** Marks an order made of a DrukArmy request; nothing for any other. */
export function DrukarmyMark({ request }: { request: number | null | undefined }) {
  const { t } = useTranslation();
  if (request === null || request === undefined) return null;
  const said = t('drukarmyOrder.badge', { request });
  return (
    <span role="img" aria-label={said} data-hint={said} className="shrink-0">
      <DrukarmyIcon className="w-4 h-4" />
    </span>
  );
}
