import { Fragment } from 'react';
import { Zap, Info } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import type { StaggerWaiting } from '../../api/client';
import { staggerBannerShown, useStaggerState } from './staggerState';

function formatDuration(seconds: number): string {
  if (seconds < 60) return `${seconds}s`;
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return s > 0 ? `${m}m ${s}s` : `${m}m`;
}

/**
 * Electrical-load diagnostic strip shown at the top of the Queue page.
 *
 * Hidden when stagger is disabled.  Refreshes every 10 s so countdown
 * numbers stay fresh without requiring user interaction.
 *
 * One segment per group: with no split the backend sends a single unlabelled
 * group and the line reads farm-wide, exactly as it always did; with a split
 * on, each phase / room gets its own `label: occupied/cap` — the cap being
 * the group's own, which a per-tag or per-location limit may have lowered.
 *
 * ``occupied`` and ``cap`` are loads. While every printer weighs 1 they count
 * printers and the line says "slots", as always; once some weigh more it drops
 * the word and the tooltip gives each printer its number.
 *
 * The tooltip lists every printer holding a slot with its state (heating /
 * interval_wait) and time to free, grouped under its label and cap, and marks
 * a wildcard printer — one with no chosen tag or location, which therefore
 * counts in every group. Under them it names who waits, the longest first.
 */
export function StaggerBanner({ className = 'mb-3' }: { className?: string }) {
  const { t } = useTranslation();
  const data = useStaggerState();

  if (!data || !staggerBannerShown(data)) return null;

  const farmWide = data.groups.length === 1 && data.groups[0].label === null;

  const weight = (load: number) => (data.loads_uneven ? ` (${load})` : '');
  const queued = (waiting: StaggerWaiting[]) =>
    t('queue.stagger.waiting', { list: waiting.map((w) => `${w.printer_name}${weight(w.load)}`).join(', ') });

  // With somebody waiting the countdown is to the first of them fitting in, whatever is free now.
  const soonest = data.groups
    .filter((g) => g.next_free_in_seconds !== null && g.next_free_in_seconds > 0)
    .map((g) => ({ seconds: g.next_free_in_seconds as number, waits: g.waiting?.length > 0 }))
    .sort((a, b) => a.seconds - b.seconds)[0];

  const busy = data.groups.filter((g) => g.slots.length > 0 || g.waiting?.length > 0);
  const tooltip = busy.length === 0
    ? t(data.loads_uneven ? 'queue.stagger.noneHeating' : 'queue.stagger.allFree')
    : busy
        .map((g) => {
          const rows = g.slots.map((s) => {
            const stateLabel = s.state === 'heating' ? t('queue.stagger.heating') : t('queue.stagger.intervalWait');
            const wild = s.wildcard ? ` (${t('queue.stagger.wildcard')})` : '';
            return `  ${s.printer_name}${weight(s.load)}${wild}: ${stateLabel}, ${formatDuration(s.seconds_to_free)}`;
          });
          if (g.waiting?.length) rows.push(`  ${queued(g.waiting)}`);
          return g.label ? [`${g.label} – ${g.occupied}/${g.cap}`, ...rows].join('\n') : rows.join('\n');
        })
        .join('\n');

  return (
    <div
      className={`${className} flex items-center gap-3 rounded-lg bg-bambu-dark-secondary border border-bambu-dark-tertiary px-3 py-2 text-sm`}
      data-hint={tooltip}
    >
      <Zap className="w-4 h-4 text-amber-600 dark:text-amber-400 shrink-0" />
      {/* ⚠️ The separators and the segment texts stay DIRECT text children of
          this span: only the dots are elements. A segment wrapped in its own
          span would split the line into pieces, and the line is asserted — and
          read — as one sentence. */}
      <span className="text-white">
        {farmWide
          ? t(data.loads_uneven ? 'queue.stagger.loads' : 'queue.stagger.slots', { occupied: data.groups[0].occupied, capacity: data.groups[0].cap })
          : data.groups.map((g, index) => (
              <Fragment key={`${g.tag_id ?? 'x'}:${g.location_id ?? 'x'}`}>
                {index > 0 && ' · '}
                {g.color && (
                  <span
                    className="inline-block w-2 h-2 rounded-full align-middle mr-1"
                    style={{ backgroundColor: g.color }}
                    aria-hidden
                  />
                )}
                {t('queue.stagger.group', { label: g.label ?? '–', occupied: g.occupied, capacity: g.cap })}
              </Fragment>
            ))}
      </span>
      {soonest && (
        <span className="text-bambu-gray">
          · {t(soonest.waits ? 'queue.stagger.nextStartIn' : 'queue.stagger.nextFreeIn', { duration: formatDuration(soonest.seconds) })}
        </span>
      )}
      <Info className="w-3.5 h-3.5 text-bambu-gray ml-auto shrink-0" />
    </div>
  );
}
