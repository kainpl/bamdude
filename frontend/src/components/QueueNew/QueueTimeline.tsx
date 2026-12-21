import { useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useQuery } from '@tanstack/react-query';
import { Layers, Pencil, Sparkles, SquareStack, XCircle } from 'lucide-react';
import { api } from '../../api/client';
import type {
  AutoQueueItem,
  PrinterQueue,
  PrintQueueItem,
  QueueTimelineBar,
  QueueTimelineUndrawnState,
} from '../../api/client';
import { formatDuration, type TimeFormat } from '../../utils/date';
import { ContextMenu, type ContextMenuItem } from '../ContextMenu';
import { TimelineAxis } from '../Queue/TimelineAxis';
import { AUTO_ACCENT } from './model';
import { clockTime, rowName } from './format';

const LANE_LABEL_WIDTH = 180;
const LANE_HEIGHT = 48;
const MIN_TRACK_WIDTH = 1200;
/** Where «now» sits in the window: a little of the past stays visible, the running prints' start. */
const NOW_OFFSET = 0.08;
/** The windows: 2 h and 6 h bring a short print up to where it can be told apart (upstream #3796). */
const RANGES = [
  { hours: 2, labelKey: 'queue.timeline.range2h' },
  { hours: 6, labelKey: 'queue.timeline.range6h' },
  { hours: 12, labelKey: 'queue.timeline.range12h' },
  { hours: 24, labelKey: 'queue.timeline.range24h' },
  { hours: 72, labelKey: 'queue.timeline.range3d' },
];
const RANGE_KEY = 'queueTimelineRangeHours';
const UNDRAWN_ORDER: QueueTimelineUndrawnState[] = ['unknown', 'unplaced', 'halted', 'later', 'elsewhere'];
const UNDRAWN_SHOWN = 12;

function tickInterval(hours: number): number {
  const hour = 3600_000;
  if (hours <= 2) return hour / 4;
  if (hours <= 6) return hour / 2;
  if (hours <= 12) return hour;
  if (hours <= 24) return 2 * hour;
  return 6 * hour;
}

interface Props {
  queues: PrinterQueue[];
  /** The rows the bars name: the queues' pending and printing rows. */
  items: PrintQueueItem[];
  autoItems: AutoQueueItem[];
  /** Draw the AutoQueue's forecast bars (the page's switch). */
  autoForecast: boolean;
  onToggleAutoForecast: () => void;
  timeFormat: TimeFormat;
  onEditItem: (item: PrintQueueItem) => void;
  onCancelItem: (item: PrintQueueItem) => void;
  /** Cancel a batch's copies in one printer's queue — a batch can sit on several printers, the lane names its own. */
  onCancelBatch: (batchId: string, queueId: number) => void;
}

/**
 * The queue timeline: the server's non-stop forecast (`GET /queue/timeline`) — every printer's own
 * rows and, with the switch on, where the AutoQueue's jobs would go if the farm never waited. The
 * page draws it; it computes no time of its own.
 */
export function QueueTimeline({
  queues,
  items,
  autoItems,
  autoForecast,
  onToggleAutoForecast,
  timeFormat,
  onEditItem,
  onCancelItem,
  onCancelBatch,
}: Props) {
  const { t } = useTranslation();
  const [hours, setHours] = useState<number>(() => {
    const saved = Number.parseInt(localStorage.getItem(RANGE_KEY) ?? '', 10);
    return RANGES.find((range) => range.hours === saved)?.hours ?? 24;
  });
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), 60_000);
    return () => window.clearInterval(id);
  }, []);

  const { data: timeline, isError } = useQuery({
    queryKey: ['queue-timeline', hours],
    queryFn: ({ signal }) => api.getQueueTimeline(hours, signal),
    refetchInterval: 60_000,
  });

  const scrollRef = useRef<HTMLDivElement>(null);
  const [trackWidth, setTrackWidth] = useState(MIN_TRACK_WIDTH);
  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    const measure = () => setTrackWidth(Math.max(MIN_TRACK_WIDTH, el.clientWidth - LANE_LABEL_WIDTH));
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  const windowMs = hours * 3600_000;
  const windowStart = now - windowMs * NOW_OFFSET;
  const windowEnd = windowStart + windowMs;
  const pxPerMs = trackWidth / windowMs;
  const ticks = useMemo(() => {
    const step = tickInterval(hours);
    const out: number[] = [];
    for (let tick = Math.ceil(windowStart / step) * step; tick <= windowEnd; tick += step) out.push(tick);
    return out;
  }, [hours, windowStart, windowEnd]);

  const rowsById = useMemo(() => new Map(items.map((row) => [row.id, row])), [items]);
  const autoById = useMemo(() => new Map(autoItems.map((job) => [job.id, job])), [autoItems]);
  const runningByPrinter = useMemo(
    () => new Map(items.filter((row) => row.status === 'printing').map((row) => [row.printer_id, row])),
    [items],
  );
  const barsByPrinter = useMemo(() => {
    const lanes = new Map<number, QueueTimelineBar[]>();
    for (const bar of timeline?.bars ?? []) {
      if (bar.auto_item_id != null && !autoForecast) continue;
      const lane = lanes.get(bar.printer_id);
      if (lane) lane.push(bar);
      else lanes.set(bar.printer_id, [bar]);
    }
    return lanes;
  }, [timeline, autoForecast]);
  const undrawn = useMemo(() => {
    const groups = new Map<QueueTimelineUndrawnState, string[]>();
    for (const entry of timeline?.undrawn ?? []) {
      if (entry.auto_item_id != null && !autoForecast) continue;
      const name = entry.auto_item_id != null
        ? (autoById.has(entry.auto_item_id) ? rowName(autoById.get(entry.auto_item_id)!) : `#${entry.auto_item_id}`)
        : entry.queue_item_id != null && rowsById.has(entry.queue_item_id)
          ? rowName(rowsById.get(entry.queue_item_id)!)
          : `#${entry.queue_item_id}`;
      const list = groups.get(entry.state);
      if (list) list.push(name);
      else groups.set(entry.state, [name]);
    }
    return UNDRAWN_ORDER.filter((state) => groups.has(state)).map((state) => ({ state, names: groups.get(state)! }));
  }, [timeline, autoForecast, autoById, rowsById]);

  // Each lane's copies of a batch: its «Cancel batch» speaks for that lane only.
  const laneBatchCount = (item: PrintQueueItem) => (item.batch_id
    ? items.filter((other) => other.batch_id === item.batch_id && other.queue_id === item.queue_id && other.status === 'pending').length
    : 0);
  const [menu, setMenu] = useState<{ x: number; y: number; item: PrintQueueItem } | null>(null);
  const menuBatch = menu ? laneBatchCount(menu.item) : 0;
  const menuItems: ContextMenuItem[] = menu
    ? [
        { label: t('queue.timeline.editItem'), icon: <Pencil className="h-4 w-4" />, onClick: () => onEditItem(menu.item) },
        {
          label: t('queue.timeline.cancelItem'),
          icon: <XCircle className="h-4 w-4" />,
          onClick: () => onCancelItem(menu.item),
          danger: true,
          disabled: menu.item.status !== 'pending',
        },
        ...(menu.item.batch_id && menuBatch > 1
          ? [
            { divider: true, label: '', onClick: () => {} } as ContextMenuItem,
            {
              label: t('queue.timeline.cancelBatch', { count: menuBatch }),
              icon: <Layers className="h-4 w-4" />,
              onClick: () => onCancelBatch(menu.item.batch_id!, menu.item.queue_id),
              danger: true,
            } as ContextMenuItem,
          ]
          : []),
      ]
    : [];

  const nowLeft = (now - windowStart) * pxPerMs;

  return (
    <div className="rounded-lg border border-bambu-dark-tertiary bg-bambu-dark-secondary" data-testid="queue-timeline">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-bambu-dark-tertiary p-2">
        <label className="flex cursor-pointer items-center gap-2 text-xs text-bambu-gray-light"
          data-hint={t('queueNew.timeline.autoForecastHint')}>
          <input type="checkbox" checked={autoForecast} onChange={onToggleAutoForecast}
            className="accent-bambu-green" data-testid="timeline-auto-forecast" />
          <Sparkles className="h-3.5 w-3.5 text-bambu-green" />
          {t('queueNew.timeline.autoForecast')}
        </label>
        <div className="flex items-center gap-2">
          <span className="text-xs text-bambu-gray">{t('queue.timeline.rangeLabel')}</span>
          <div className="flex gap-1">
            {RANGES.map((range) => (
              <button key={range.hours} type="button"
                onClick={() => {
                  setHours(range.hours);
                  localStorage.setItem(RANGE_KEY, String(range.hours));
                }}
                className={`rounded border px-2 py-1 text-xs transition-colors ${hours === range.hours
                  ? 'border-bambu-green bg-bambu-green text-white'
                  : 'border-bambu-dark-tertiary bg-bambu-dark text-bambu-gray hover:text-white'}`}>
                {t(range.labelKey)}
              </button>
            ))}
          </div>
        </div>
      </div>
      <p className="border-b border-bambu-dark-tertiary px-3 py-1.5 text-[11px] text-bambu-gray">
        {t('queueNew.timeline.nonstopNote')}
      </p>

      {isError && (
        <p className="px-3 py-4 text-sm text-red-700 dark:text-red-400">{t('queueNew.timeline.failed')}</p>
      )}
      {timeline?.too_large && (
        <p className="px-3 py-4 text-sm text-amber-700 dark:text-amber-400">{t('queueNew.timeline.tooLarge')}</p>
      )}

      <div ref={scrollRef} className="overflow-x-auto">
        <div style={{ width: LANE_LABEL_WIDTH + trackWidth, minWidth: '100%' }}>
          <TimelineAxis ticks={ticks} windowStartMs={windowStart} windowDurationMs={windowMs} nowMs={now}
            laneLabelWidth={LANE_LABEL_WIDTH} trackWidth={trackWidth} />
          <div className="relative">
            {queues.map((queue) => {
              const bars = barsByPrinter.get(queue.printer_id) ?? [];
              return (
                <div key={queue.id} className="flex border-b border-bambu-dark-tertiary/50 last:border-b-0"
                  style={{ height: LANE_HEIGHT }} data-testid={`timeline-lane-${queue.printer_id}`}>
                  <div className="sticky left-0 z-10 flex shrink-0 flex-col justify-center border-r border-bambu-dark-tertiary bg-bambu-dark-secondary px-3"
                    style={{ width: LANE_LABEL_WIDTH }}>
                    <span className="truncate text-sm text-white">{queue.printer_name || `#${queue.printer_id}`}</span>
                    {queue.plate_changer_empty ? (
                      <span className="flex items-center gap-1 truncate text-[10px] text-red-700 dark:text-red-400"
                        data-hint={t('queue.plateChanger.note')} data-testid={`timeline-plate-changer-${queue.printer_id}`}>
                        <SquareStack className="h-2.5 w-2.5 shrink-0" />
                        {t('printers.plateChanger.empty')}
                      </span>
                    ) : queue.printer_model && <span className="truncate text-[10px] text-bambu-gray">{queue.printer_model}</span>}
                  </div>
                  <div className="relative flex-1" style={{ width: trackWidth }}>
                    {bars.length === 0 && timeline && (
                      <div className={`absolute inset-0 flex items-center pl-2 text-[11px] ${queue.plate_changer_empty ? 'text-red-700 dark:text-red-400' : 'text-bambu-gray/70'}`}>
                        {t(queue.plate_changer_empty ? 'queue.plateChanger.laneWaiting' : 'queue.timeline.emptyQueue')}
                      </div>
                    )}
                    {bars.map((bar) => {
                      const row = bar.queue_item_id != null
                        ? rowsById.get(bar.queue_item_id)
                        : bar.running ? runningByPrinter.get(bar.printer_id) : undefined;
                      const job = bar.auto_item_id != null ? autoById.get(bar.auto_item_id) : undefined;
                      // A running print starts where it really started: the forecast's clock starts now.
                      const start = bar.running && row?.started_at ? Date.parse(row.started_at) : Date.parse(bar.start);
                      const finish = bar.finish ? Date.parse(bar.finish) : null;
                      return (
                        <Bar key={`${bar.printer_id}-${bar.queue_item_id ?? ''}-${bar.auto_item_id ?? ''}-${bar.start}`}
                          bar={bar} start={start} finish={finish} windowStart={windowStart} windowEnd={windowEnd}
                          pxPerMs={pxPerMs} trackWidth={trackWidth} timeFormat={timeFormat}
                          name={row ? rowName(row) : job ? rowName(job) : null}
                          onContextMenu={row && row.status === 'pending' ? (event) => {
                            event.preventDefault();
                            setMenu({ x: event.clientX, y: event.clientY, item: row });
                          } : undefined}
                          onClick={row && row.status === 'pending' ? () => onEditItem(row) : undefined} />
                      );
                    })}
                  </div>
                </div>
              );
            })}
            <div className="pointer-events-none absolute top-0 bottom-0 w-px bg-red-400/70"
              style={{ left: LANE_LABEL_WIDTH + nowLeft }} />
          </div>
        </div>
      </div>

      {undrawn.length > 0 && (
        <div className="space-y-1.5 border-t border-bambu-dark-tertiary px-3 py-2" data-testid="timeline-undrawn">
          <div className="text-xs font-medium text-bambu-gray-light">{t('queueNew.timeline.undrawnTitle')}</div>
          {undrawn.map(({ state, names }) => (
            <div key={state} className="text-xs text-bambu-gray" data-testid={`timeline-undrawn-${state}`}>
              <span className="text-bambu-gray-light">{t(`queueNew.timeline.undrawn.${state}`)} ({names.length}):</span>{' '}
              {names.slice(0, UNDRAWN_SHOWN).join(', ')}
              {names.length > UNDRAWN_SHOWN && ` ${t('queueNew.timeline.andMore', { count: names.length - UNDRAWN_SHOWN })}`}
            </div>
          ))}
        </div>
      )}

      {menu && <ContextMenu x={menu.x} y={menu.y} items={menuItems} onClose={() => setMenu(null)} />}
    </div>
  );
}

interface BarProps {
  bar: QueueTimelineBar;
  start: number;
  finish: number | null;
  windowStart: number;
  windowEnd: number;
  pxPerMs: number;
  trackWidth: number;
  timeFormat: TimeFormat;
  name: string | null;
  onClick?: () => void;
  onContextMenu?: (event: React.MouseEvent) => void;
}

function Bar({ bar, start, finish, windowStart, windowEnd, pxPerMs, trackWidth, timeFormat, name, onClick, onContextMenu }: BarProps) {
  const { t } = useTranslation();
  const end = finish ?? windowEnd;
  if (end < windowStart || start > windowEnd) return null;
  const left = Math.max(0, (start - windowStart) * pxPerMs);
  const right = Math.min(trackWidth, (end - windowStart) * pxPerMs);
  const width = Math.max(2, right - left);
  const forecast = bar.auto_item_id != null;
  const label = `${bar.exact ? '' : '≈ '}${name ?? (forecast ? t('queueNew.timeline.forecastBar') : '')}`;
  const lines = [
    name ?? '',
    forecast ? t('queueNew.timeline.forecastBar') : '',
    finish != null
      ? `${clockTime(start, timeFormat)} – ${clockTime(finish, timeFormat)} · ${formatDuration((finish - start) / 1000, t)}`
      : `${clockTime(start, timeFormat)} – ? · ${t('queueNew.timeline.openEnded')}`,
    bar.exact ? '' : t('queueNew.timeline.inexact'),
  ].filter(Boolean);
  const tone = bar.running
    ? 'border-bambu-green bg-bambu-green/25'
    : forecast
      ? 'border-dashed border-bambu-green/60'
      : 'border-bambu-dark-tertiary bg-bambu-dark hover:border-bambu-green';
  const style: React.CSSProperties = { left, width };
  if (forecast && !bar.running) {
    style.backgroundImage = `repeating-linear-gradient(135deg, ${AUTO_ACCENT}2e 0 6px, transparent 6px 12px)`;
  }
  if (finish == null) style.maskImage = 'linear-gradient(to right, black 60%, transparent)';
  return (
    <div role={onClick ? 'button' : undefined} onClick={onClick} onContextMenu={onContextMenu}
      data-hint={lines.join('\n')}
      data-testid={forecast ? `timeline-auto-${bar.auto_item_id}` : `timeline-row-${bar.queue_item_id ?? 'running'}`}
      className={`absolute top-1.5 bottom-1.5 flex items-center overflow-hidden rounded border px-1.5 text-[11px] text-white ${tone} ${bar.exact ? '' : 'opacity-60'} ${onClick ? 'cursor-pointer' : ''}`}
      style={style}>
      {width > 36 && <span className="truncate">{label}</span>}
    </div>
  );
}
