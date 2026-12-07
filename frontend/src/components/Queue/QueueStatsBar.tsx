import { useMemo } from 'react';
import { useTranslation } from 'react-i18next';
import { useQuery } from '@tanstack/react-query';
import { Printer as PrinterIcon, ListTodo, AlertTriangle, OctagonPause, Timer, Shuffle } from 'lucide-react';
import { api, type FarmForecast, type PrinterQueue } from '../../api/client';
import { farmQueryResumeOptions } from '../../api/farmReadBudget';

interface Props {
  queues: PrinterQueue[] | undefined;
  /** Auto-queue items still waiting to be routed to a printer.
   *
   * Counted separately from ``pending``, which is per-printer queues only.
   * Auto-Queue holds at most one placed item per printer at a time, so the rest
   * of a batch legitimately sits here — reporting "Pending 0" while eight jobs
   * waited is what made a working Auto-Queue look dead. */
  unassignedCount: number;
  /** The AutoQueue's failed jobs: they wait for a person too. */
  autoFailedCount?: number;
  /** Jobs waiting in the printers' queues; absent = the queues' own counts. */
  pendingCount?: number;
  /** A forecast given by the page (the new queue page's demo): the farm is not asked. */
  forecast?: FarmForecast | null;
  className?: string;
}

/** One reading of the bar. `hint` is a small second line under the value —
 *  only the estimate tile carries one today, and it says why the number is
 *  what it is rather than repeating it. */
interface Tile {
  key: string;
  icon: typeof PrinterIcon;
  label: string;
  value: string | number;
  tone: string;
  hint?: string;
  /** What the number counts, on hovering the tile's icon. */
  about: string;
}

function formatDuration(totalSeconds: number): string {
  if (!Number.isFinite(totalSeconds) || totalSeconds <= 0) return '0m';
  const totalMinutes = Math.round(totalSeconds / 60);
  const hours = Math.floor(totalMinutes / 60);
  const minutes = totalMinutes % 60;
  if (hours > 0 && minutes > 0) return `${hours}h ${minutes}m`;
  if (hours > 0) return `${hours}h`;
  return `${minutes}m`;
}

export function QueueStatsBar({ queues, unassignedCount, autoFailedCount = 0, pendingCount, forecast: given, className = 'mb-4' }: Props) {
  const { t } = useTranslation();

  // The queue page owns the 30 s refresh; this is only a second observer.
  const { data: served } = useQuery({
    ...farmQueryResumeOptions,
    queryKey: ['queue-forecast'],
    queryFn: ({ signal }) => api.getQueueForecast(signal),
    enabled: given === undefined,
  });
  const forecast = given === undefined ? served : given;

  const stats = useMemo(() => {
    const printing = queues?.filter(q => q.status === 'printing').length ?? 0;
    const pending = pendingCount ?? queues?.reduce((sum, q) => sum + q.pending_count, 0) ?? 0;
    // Stopped: the queues that take no next job until Resume — halted by an error, or paused (by its operator or by
    // itself). The rule of the card's own badge (``effective_queue_state``): an error first, then any pause.
    const error = queues?.filter(q => q.status === 'error').length ?? 0;
    const paused = queues?.filter(q => q.status !== 'error' && (q.is_paused || q.status === 'paused')).length ?? 0;
    // Waiting for a person: the jobs below the queues (the counters of their rows) and the AutoQueue's failed ones.
    const sum = (pick: (q: PrinterQueue) => number) => queues?.reduce((total, q) => total + pick(q), 0) ?? 0;
    const failed = sum(q => q.failed_count) + autoFailedCount;
    const cancelled = sum(q => q.cancelled_count);
    const skipped = sum(q => q.skipped_count);
    return { printing, pending, error, paused, failed, cancelled, skipped };
  }, [queues, pendingCount, autoFailedCount]);
  const split = (parts: [string, number][]) =>
    parts.filter(([, count]) => count > 0).map(([key, count]) => t(`queue.stats.split.${key}`, { count })).join(' · ') || undefined;
  const stopped = stats.error + stats.paused;
  const attention = stats.failed + stats.cancelled + stats.skipped;

  const tiles: Tile[] = [
    {
      key: 'printing',
      icon: PrinterIcon,
      label: t('queue.stats.printing'),
      value: stats.printing,
      tone: 'text-blue-700 dark:text-blue-400',
      about: t('queue.stats.about.printing'),
    },
    {
      key: 'pending',
      icon: ListTodo,
      label: t('queue.stats.pending'),
      value: stats.pending,
      tone: 'text-white',
      about: t('queue.stats.about.pending'),
    },
    // Always shown, zero included. Auto-Queue is a permanent fixture of this
    // page, so its backlog should be a permanent reading too — a tile that
    // appears only when non-zero teaches nobody where staged work lives, and
    // "no tile" reads the same as "nothing waiting" only if you already knew
    // the tile could appear at all.
    {
      key: 'unassigned',
      icon: Shuffle,
      label: t('queue.stats.awaitingRouting'),
      value: unassignedCount,
      tone: unassignedCount > 0 ? 'text-amber-600 dark:text-amber-400' : 'text-bambu-gray',
      about: t('queue.stats.about.awaitingRouting'),
    },
    {
      key: 'remaining',
      icon: Timer,
      label: t('queue.stats.estimatedRemaining'),
      value: formatDuration(forecast?.free_seconds ?? 0),
      tone: 'text-bambu-green',
      about: t('queue.stats.about.estimatedRemaining'),
      // Why the number can read «0m» with printers running: a queued row or a
      // print whose 3MF has not been attached carries no estimate, and the
      // simulation counts those rather than defaulting them to two hours.
      hint: forecast && forecast.unknown_prints > 0
        ? t('farmForecast.unknownPrints', { count: forecast.unknown_prints })
        : undefined,
    },
    {
      key: 'stopped',
      icon: OctagonPause,
      label: t('queue.stats.stopped'),
      value: stopped,
      tone: stats.error > 0 ? 'text-red-400' : stats.paused > 0 ? 'text-amber-600 dark:text-amber-400' : 'text-bambu-gray',
      hint: split([['error', stats.error], ['paused', stats.paused]]),
      about: t('queue.stats.about.stopped'),
    },
    {
      key: 'attention',
      icon: AlertTriangle,
      label: t('queue.stats.attention'),
      value: attention,
      tone: stats.failed > 0 ? 'text-red-400' : attention > 0 ? 'text-amber-600 dark:text-amber-400' : 'text-bambu-gray',
      hint: split([['failed', stats.failed], ['cancelled', stats.cancelled], ['skipped', stats.skipped]]),
      about: t('queue.stats.about.attention'),
    },
  ];

  return (
    <div className={`grid grid-cols-2 md:grid-cols-3 xl:grid-cols-6 gap-2 ${className}`}>
      {tiles.map(({ key, icon: Icon, label, value, tone, hint, about }) => (
        <div
          key={key}
          className="flex items-center gap-3 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg px-3 py-2"
        >
          <span className="shrink-0 cursor-help" title={about} aria-label={about} role="img" data-testid={`stats-about-${key}`}>
            <Icon className={`w-5 h-5 ${tone}`} aria-hidden />
          </span>
          <div className="min-w-0">
            <div className="text-[10px] uppercase tracking-wide text-bambu-gray truncate">{label}</div>
            <div className={`text-lg font-semibold ${tone} leading-tight`}>{value}</div>
            {hint && <div className="text-[10px] text-bambu-gray truncate" title={hint}>{hint}</div>}
          </div>
        </div>
      ))}
    </div>
  );
}
