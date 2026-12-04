import { useTranslation } from 'react-i18next';
import { History } from 'lucide-react';
import type { VersionLag } from '../../api/client';

/**
 * «N jobs on the previous version» — the way into the wizard that moves them (spec library-file-new-version r3,
 * §5); the jobs without a copy of their own print the current file anyway and are a separate, plain mark. Nothing
 * at all while nothing waits, or while a share's stored hash may be stale (``lag`` null).
 */
export function VersionLagBadge({ lag, onOpen }: { lag: VersionLag | null | undefined; onOpen?: () => void }) {
  const { t } = useTranslation();
  if (!lag || (lag.pending_on_previous <= 0 && lag.prints_current_file <= 0)) return null;
  const onPrevious = t('versionMigration.lag.onPrevious', { count: lag.pending_on_previous });
  return (
    <span className="inline-flex items-center gap-2 flex-wrap">
      {lag.pending_on_previous > 0 &&
        (onOpen ? (
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              onOpen();
            }}
            className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs bg-amber-100 text-amber-800 dark:bg-amber-500/15 dark:text-amber-300 hover:underline"
          >
            <History className="w-3 h-3" />
            {onPrevious}
          </button>
        ) : (
          <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs bg-amber-100 text-amber-800 dark:bg-amber-500/15 dark:text-amber-300">
            <History className="w-3 h-3" />
            {onPrevious}
          </span>
        ))}
      {lag.prints_current_file > 0 && (
        <span className="px-2 py-0.5 rounded-full text-xs bg-bambu-dark text-bambu-gray">
          {t('versionMigration.lag.printsCurrent', { count: lag.prints_current_file })}
        </span>
      )}
    </span>
  );
}

/**
 * A waiting queue job whose own copy is the file's previous version (spec library-file-new-version r3, §5): it will
 * print those bytes until the wizard moves it. Nothing for a job on the current bytes, or from an older server.
 */
export function OnPreviousVersionMark({ item }: { item: { on_previous_version?: boolean } }) {
  const { t } = useTranslation();
  if (!item.on_previous_version) return null;
  return (
    <span className="inline-flex items-center gap-1 px-1 rounded text-[10px] font-medium bg-amber-400/20 text-amber-700 dark:text-amber-400 flex-shrink-0">
      <History className="w-3 h-3" aria-hidden="true" />
      {t('versionMigration.onPreviousVersion')}
    </span>
  );
}
