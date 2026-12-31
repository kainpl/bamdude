import { useTranslation } from 'react-i18next';

import type { DrukArmyChangesLine, DrukArmyOrder } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { Button } from '../Button';
import { useChangeCounts } from './fileChangeWords';

/** What the server asks of who opens the window. */
const RIGHTS = ['drukarmy:auth', 'orders:update', 'products:create', 'products:update', 'library:upload'] as const;
const OVER = new Set(['fulfilled', 'cancelled']);

/** How PrintArmy's list of files differs from the order's; grey once its person has left the order as it is. */
export function FileChanges({ changes, onOpen }: { changes: DrukArmyChangesLine; onOpen: () => void }) {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const counts = useChangeCounts();
  return (
    <div className="flex flex-wrap items-center justify-between gap-2">
      <p className={`min-w-0 text-sm break-words ${changes.settled ? 'text-bambu-gray' : 'text-amber-700 dark:text-amber-400'}`}>
        {changes.settled
          ? t('drukarmyChanges.settled', { count: changes.files })
          : t('drukarmyChanges.line', { changes: counts(changes) })}
      </p>
      {changes.can_open && RIGHTS.every((right) => hasPermission(right)) && (
        <Button size="sm" variant="secondary" onClick={onOpen}>{t('drukarmyChanges.review')}</Button>
      )}
    </div>
  );
}

/** Asks for the list now, without waiting for the day's reading. */
export function CheckFiles({ block, active, onOpen }: { block: DrukArmyOrder; active: boolean; onOpen: () => void }) {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const { mine, changes, line_id: line, take } = block;
  if (!mine || changes !== null || !active || line === null || !take.connected || OVER.has(take.state)) return null;
  if (!RIGHTS.every((right) => hasPermission(right))) return null;
  return <Button size="sm" variant="secondary" onClick={onOpen}>{t('drukarmyChanges.check')}</Button>;
}
