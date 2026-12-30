import { useTranslation } from 'react-i18next';

import { Button } from '../Button';
import type { TheirRecipient } from './useTheirRecipient';

/** How the reading of the recipient went, what a field cannot hold, and the press that reads it again. */
export function TheirRecipientNote({ theirs }: { theirs: TheirRecipient }) {
  const { t } = useTranslation();
  const { found, error } = theirs;
  if (theirs.reading) return <p role="status" className="text-xs text-bambu-gray">{t('drukarmyShip.recipient.reading')}</p>;
  if (found) {
    return (
      <div className="space-y-1 text-xs text-bambu-gray">
        <p>{t('drukarmyShip.recipient.hint')}</p>
        {found.rest && (
          <p>
            {t('drukarmyShip.recipient.rest')} <span className="whitespace-pre-line break-words text-white">{found.rest}</span>
          </p>
        )}
      </div>
    );
  }
  const words = error ? t('drukarmyShip.recipient.failed', { reason: error.message }) : found === null ? t('drukarmyShip.recipient.none') : null;
  if (!words && !theirs.waits) return null;
  return (
    <div className="flex flex-wrap items-center gap-2 text-xs text-amber-700 dark:text-amber-400">
      {words && <p>{words}</p>}
      <Button type="button" size="sm" variant="secondary" onClick={theirs.read}>
        {t('drukarmyShip.recipient.fill')}
      </Button>
    </div>
  );
}
