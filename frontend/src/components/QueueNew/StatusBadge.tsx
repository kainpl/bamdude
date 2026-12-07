import { useTranslation } from 'react-i18next';

const STATUS_BADGE: Record<string, { bg: string; text: string }> = {
  idle: { bg: 'bg-bambu-green/20', text: 'text-bambu-green' },
  printing: { bg: 'bg-blue-400/20', text: 'text-blue-700 dark:text-blue-400' },
  paused: { bg: 'bg-yellow-400/20', text: 'text-yellow-700 dark:text-yellow-400' },
  error: { bg: 'bg-red-400/20', text: 'text-red-700 dark:text-red-400' },
};

/** A printer queue's own state — idle, printing, paused or halted by an error — in a section's header. */
export function StatusBadge({ status }: { status: string }) {
  const { t } = useTranslation();
  const style = STATUS_BADGE[status] ?? STATUS_BADGE.idle;
  return (
    <span className={`text-xs px-2 py-0.5 rounded-full font-medium ${style.bg} ${style.text}`}>
      {t(`queueCard.status.${status}`)}
    </span>
  );
}
