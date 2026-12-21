import { useMemo } from 'react';
import { useTranslation } from 'react-i18next';
import { useQuery } from '@tanstack/react-query';
import { Printer as PrinterIcon, ListTodo, AlertTriangle, OctagonPause, Timer, Shuffle } from 'lucide-react';
import { api, type PrinterQueue } from '../../api/client';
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
  /**
   * The jobs standing below the printers' queues now — failed, cancelled, skipped — as the page reads them;
   * `undefined` while not read. Never the queue's own failed / cancelled counters: those count the queue's
   * print history (its archives), not the rows still waiting for a person.
   */
  belowQueues: readonly { status: string }[] | undefined;
  /** The AutoQueue's failed jobs: they wait for a person too. `undefined` while not read. */
  autoFailedCount: number | undefined;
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

export function QueueStatsBar({ queues, unassignedCount, belowQueues, autoFailedCount, className = 'mb-4' }: Props) {
  const { t } = useTranslation();

  // The queue page owns the 30 s refresh; this is only a second observer.
  const { data: forecast } = useQuery({
    ...farmQueryResumeOptions,
    queryKey: ['queue-forecast'],
    queryFn: ({ signal }) => api.getQueueForecast(signal),
  });

  const stats = useMemo(() => {
    const printing = queues?.filter(q => q.status === 'printing').length ?? 0;
    const pending = queues?.reduce((sum, q) => sum + q.pending_count, 0) ?? 0;
    // Stopped: the queues that take no next job until Resume — halted by an error, or paused (by its operator or by
    // itself). The rule of the card's own badge (``effective_queue_state``): an error first, then any pause.
    const error = queues?.filter(q => q.status === 'error').length ?? 0;
    const paused = queues?.filter(q => q.status !== 'error' && (q.is_paused || q.status === 'paused')).length ?? 0;
    // A printer whose plate changer is empty takes no next job either, until someone refills it — counted once, after
    // an error or a pause of its own.
    const noPlates = queues?.filter(q => q.plate_changer_empty && q.status !== 'error' && !q.is_paused && q.status !== 'paused').length ?? 0;
    // Waiting for a person: the jobs standing below the queues and the AutoQueue's failed ones — unknown until both
    // are read, never a partial count.
    const below = (status: string) => belowQueues?.filter(row => row.status === status).length ?? 0;
    const known = belowQueues !== undefined && autoFailedCount !== undefined;
    const failed = below('failed') + (autoFailedCount ?? 0);
    const cancelled = below('cancelled');
    const skipped = below('skipped');
    return { printing, pending, error, paused, noPlates, known, failed, cancelled, skipped };
  }, [queues, belowQueues, autoFailedCount]);
  const split = (parts: [string, number][]) =>
    parts.filter(([, count]) => count > 0).map(([key, count]) => t(`queue.stats.split.${key}`, { count })).join(' · ') || undefined;
  const stopped = stats.error + stats.paused + stats.noPlates;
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
      tone: stats.error + stats.noPlates > 0 ? 'text-red-400' : stats.paused > 0 ? 'text-amber-600 dark:text-amber-400' : 'text-bambu-gray',
      hint: split([['error', stats.error], ['paused', stats.paused], ['noPlates', stats.noPlates]]),
      about: t('queue.stats.about.stopped'),
    },
    {
      key: 'attention',
      icon: AlertTriangle,
      label: t('queue.stats.attention'),
      value: stats.known ? attention : '–',
      tone: !stats.known ? 'text-bambu-gray' : stats.failed > 0 ? 'text-red-400' : attention > 0 ? 'text-amber-600 dark:text-amber-400' : 'text-bambu-gray',
      hint: stats.known ? split([['failed', stats.failed], ['cancelled', stats.cancelled], ['skipped', stats.skipped]]) : undefined,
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
          <span className="shrink-0 cursor-help" data-hint={about} aria-label={about} role="img" data-testid={`stats-about-${key}`}>
            <Icon className={`w-5 h-5 ${tone}`} aria-hidden />
          </span>
          <div className="min-w-0">
            <div className="text-[10px] uppercase tracking-wide text-bambu-gray truncate">{label}</div>
            <div className={`text-lg font-semibold ${tone} leading-tight`}>{value}</div>
            {hint && <div className="text-[10px] text-bambu-gray truncate" data-hint={hint}>{hint}</div>}
          </div>
        </div>
      ))}
    </div>
  );
}
