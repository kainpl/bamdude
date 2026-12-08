import { List } from 'lucide-react';
import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import { useQueueStatus } from '../hooks/useQueueStatus';

export function QueueStateBadge({ printerId, bordered = false }: { printerId: number; bordered?: boolean }) {
  const { t } = useTranslation();
  const { data, isError, isEnabled } = useQueueStatus();
  if (!isEnabled) return null;
  const state = data?.queues.find(row => row.printer_id === printerId)?.effective_state ?? 'unknown';
  const title = `${t('nav.queue')}: ${t(`queueOperator.state.${state}`)}${isError ? ` · ${t('queueOperator.stale')}` : ''}`;
  // A pill like the plate pill beside the printer's state: the queue's own
  // state in its colour, on a tint of it. The wrapper is a flex box so the pill
  // sits on the centre line of a footer row, not on the text baseline.
  const tone = state === 'error' ? 'bg-red-100 dark:bg-red-500/20 text-red-700 dark:text-red-400'
    : state === 'paused' ? 'bg-yellow-100 dark:bg-yellow-500/20 text-yellow-700 dark:text-yellow-400'
    : state === 'printing' ? 'bg-blue-100 dark:bg-blue-500/20 text-blue-700 dark:text-blue-400'
    : 'bg-bambu-dark-tertiary text-bambu-gray-light';
  return <div className={bordered ? "flex pt-2 mt-2 border-t border-bambu-dark-tertiary" : "flex shrink-0"}><Link to="/queue" data-hint={title} aria-label={title}
    className={`inline-flex min-w-0 max-w-full shrink-0 items-center gap-1 rounded-full px-2 py-0.5 text-[length:var(--pc-t10,10px)] font-medium transition-opacity hover:opacity-80 ${tone}`}>
    <List className="h-3 w-3 shrink-0" /><span className="truncate">{t(`queueOperator.state.${state}`)}</span>
  </Link></div>;
}
