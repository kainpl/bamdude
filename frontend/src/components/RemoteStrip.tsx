import { useState } from 'react';
import { Clock, X } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { useFormatWhen } from '../hooks/useFormatWhen';
import { useRemote } from '../hooks/useRemote';

const CLOSED_KEY = 'bamdude_remote_strip_closed';
/** A week, a day and an hour before the end: each says so again. */
const STEPS = [3600, 86_400, 604_800];

/** Says above every page opened from afar that its time is ending. */
export function RemoteStrip() {
  const { t } = useTranslation();
  const formatWhen = useFormatWhen();
  const remote = useRemote();
  const [closed, setClosed] = useState(() => localStorage.getItem(CLOSED_KEY));

  const left = remote?.seconds_left ?? null;
  const step = left === null ? undefined : STEPS.find((seconds) => left <= seconds);
  const here = `${remote?.until}/${step}`;
  if (step === undefined || closed === here) return null;

  return (
    <div
      role="status"
      className="flex items-center justify-between gap-3 border-b border-amber-300 bg-amber-100 px-4 py-2 text-sm text-amber-800 dark:border-amber-500/30 dark:bg-amber-500/20 dark:text-amber-200"
    >
      <span className="flex items-center gap-2">
        <Clock className="h-4 w-4 shrink-0" />
        {t('remote.ending', { when: formatWhen(remote?.until ?? null) })}
      </span>
      <button
        type="button"
        aria-label={t('common.close')}
        onClick={() => {
          localStorage.setItem(CLOSED_KEY, here);
          setClosed(here);
        }}
        className="shrink-0 rounded p-1 hover:bg-amber-200 dark:hover:bg-amber-500/20"
      >
        <X className="h-4 w-4" />
      </button>
    </div>
  );
}
