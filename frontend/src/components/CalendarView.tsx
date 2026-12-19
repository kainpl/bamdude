import { useState, useMemo } from 'react';
import { useTranslation } from 'react-i18next';
import { useQuery } from '@tanstack/react-query';
import type { AggregateBucket } from '../api/client';
import { api } from '../api/client';
import { formatTimeOnly, parseUTCDate, type TimeFormat } from '../utils/date';
import { getArchiveStatusBadge, isFailureStatus } from '../utils/archiveStatus';
import { calendarRange } from '../utils/period';

interface CalendarViewProps {
  /**
   * Per-day counts from `GET /statistics/aggregate`, already keyed in this
   * browser's own zone.
   *
   * ⚠️ The grid used to be built by grouping every archive row of the window in
   * the browser. On a busy farm that window overran the slim endpoint's
   * undeclared 10 000-row cap, and because the rows came newest-first the days
   * that silently vanished were the *start* of the month being looked at.
   */
  buckets: AggregateBucket[];
  printerMap?: Map<number, string>;
  /** The days to draw (`YYYY-MM-DD`, local, both included) – the page's
   *  `calendarRange`. Without them, the last 30 days. */
  dateFrom?: string;
  dateTo?: string;
}

// Day names resolved via Intl at render time for proper localization

export function CalendarView({ buckets, printerMap, dateFrom, dateTo }: CalendarViewProps) {
  const { t } = useTranslation();
  const [selectedDate, setSelectedDate] = useState<string | null>(null);

  // Pull system time format so per-event timestamps respect the 12h/24h
  // preference. Day names + selected-date header keep using browser locale
  // (Intl.DateTimeFormat handles full weekday/month names better than the
  // explicit MM/DD/YYYY date_format choices, which would produce harsh
  // numeric output for a calendar header).
  const { data: settings } = useQuery({
    queryKey: ['ui-preferences'],
    queryFn: api.getUiPreferences,
    staleTime: 60_000,
  });
  const timeFormat = (settings?.time_format ?? 'system') as TimeFormat;

  // The prints of one day arrive only when a day is actually opened — the grid
  // itself needs counts, not rows.
  const { data: dayPage, isLoading: dayLoading } = useQuery({
    queryKey: ['archives', { date_from: selectedDate, date_to: selectedDate, per_page: 200 }],
    queryFn: () => api.getArchives({ date_from: selectedDate!, date_to: selectedDate!, per_page: 200 }),
    enabled: selectedDate !== null,
  });
  const selectedArchives = dayPage?.data ?? [];

  // The days of the range, its last day first (local midnights).
  const days = useMemo(() => {
    const range = calendarRange({ dateFrom, dateTo });
    const [fy, fm, fd] = range.dateFrom.split('-').map(Number);
    const [ty, tm, td] = range.dateTo.split('-').map(Number);
    const first = new Date(fy, fm - 1, fd);
    const result: Date[] = [];
    for (let d = new Date(ty, tm - 1, td); d >= first; d = new Date(d.getFullYear(), d.getMonth(), d.getDate() - 1)) {
      result.push(d);
    }
    return result;
  }, [dateFrom, dateTo]);

  // A print's day is the day it was CREATED (`started`, keyed on `created_at`) —
  // the same axis, in the same zone, as the list an opened day shows
  // (`GET /archives?date_from=&date_to=` filters `created_at`) and as statistics
  // select a period. Counted on `ended` (`completed_at`), a print that ran past
  // midnight was in one day's number and in the other day's list.
  const countsByDate = useMemo(() => {
    const map = new Map<string, { count: number; success: number; failed: number }>();
    buckets.forEach(bucket => {
      map.set(bucket.at, {
        count: bucket.started.prints,
        success: bucket.started.completed,
        failed: bucket.started.failed,
      });
    });
    return map;
  }, [buckets]);

  const today = new Date();
  today.setHours(0, 0, 0, 0);

  // Totals of the range drawn
  const totalPrints = buckets.reduce((sum, b) => sum + b.started.prints, 0);
  const successCount = buckets.reduce((sum, b) => sum + b.started.completed, 0);
  const failedCount = buckets.reduce((sum, b) => sum + b.started.failed, 0);

  // Find max prints per day for scaling
  const maxPerDay = useMemo(() => {
    let max = 0;
    for (const day of countsByDate.values()) {
      if (day.count > max) max = day.count;
    }
    return max || 1;
  }, [countsByDate]);

  const handleDateSelect = (dateKey: string) => {
    setSelectedDate(dateKey === selectedDate ? null : dateKey);
  };

  return (
    <div className="flex flex-col lg:flex-row gap-4">
      {/* Calendar */}
      <div className="flex-1">
        {/* Stats row */}
        <div className="grid grid-cols-3 gap-4 text-center mb-4">
          <div>
            <div className="text-2xl font-bold text-white">{totalPrints}</div>
            <div className="text-xs text-bambu-gray">{t('archives.calendar.totalPrints')}</div>
          </div>
          <div>
            <div className="text-2xl font-bold text-green-700 dark:text-green-400">{successCount}</div>
            <div className="text-xs text-bambu-gray">{t('archives.calendar.successful', 'Successful')}</div>
          </div>
          <div>
            <div className="text-2xl font-bold text-red-700 dark:text-red-400">{failedCount}</div>
            <div className="text-xs text-bambu-gray">{t('archives.calendar.failed', 'Failed')}</div>
          </div>
        </div>

        {/* Day headers */}
        <div className="grid grid-cols-7 gap-1 mb-1">
          {Array.from({ length: 7 }, (_, i) => (
            <div key={i} className="text-center text-xs text-bambu-gray py-1">
              {new Date(2024, 0, i).toLocaleDateString(undefined, { weekday: 'short' })}
            </div>
          ))}
        </div>

        {/* Leading empty cells to align first day to correct weekday */}
        <div className="grid grid-cols-7 gap-1">
          {Array.from({ length: days[0].getDay() }, (_, i) => (
            <div key={`pad-${i}`} className="aspect-square" />
          ))}

          {days.map(day => {
            const dateKey = `${day.getFullYear()}-${String(day.getMonth() + 1).padStart(2, '0')}-${String(day.getDate()).padStart(2, '0')}`;
            const dayCounts = countsByDate.get(dateKey);
            const count = dayCounts?.count ?? 0;
            const isToday = day.getTime() === today.getTime();
            const isSelected = dateKey === selectedDate;
            const daySuccess = dayCounts?.success ?? 0;
            const dayFailed = dayCounts?.failed ?? 0;

            // Intensity based on count relative to max
            const intensity = count > 0 ? Math.max(0.15, count / maxPerDay) : 0;

            // Color: green if all ok, yellow if mixed, red if all failed
            let bgColor = 'transparent';
            if (count > 0) {
              if (dayFailed > 0 && daySuccess === 0) {
                bgColor = `rgba(248, 113, 113, ${intensity})`; // red
              } else if (dayFailed > 0) {
                bgColor = `rgba(250, 204, 21, ${intensity})`; // yellow
              } else {
                bgColor = `rgba(0, 174, 66, ${intensity})`; // bambu green
              }
            }

            return (
              <button
                key={dateKey}
                onClick={() => handleDateSelect(dateKey)}
                className={`aspect-square rounded-lg flex flex-col items-center justify-center relative transition-colors ${
                  isSelected
                    ? 'ring-2 ring-bambu-green bg-bambu-green/20'
                    : isToday
                    ? 'ring-2 ring-bambu-green'
                    : ''
                }`}
                style={!isSelected ? { backgroundColor: bgColor } : undefined}
                data-hint={count > 0 ? `${dateKey}: ${count} (✓${daySuccess} ✗${dayFailed})` : dateKey}
              >
                <span className={`text-sm font-medium ${
                  isToday ? 'text-bambu-green' : count > 0 ? 'text-white' : 'text-bambu-gray'
                }`}>
                  {day.getDate()}
                </span>
                {count > 0 && (
                  <span className="text-[10px] font-medium text-white/80">{count}</span>
                )}
              </button>
            );
          })}
        </div>
      </div>

      {/* Selected day details */}
      <div className="lg:w-80 bg-bambu-dark rounded-xl p-4">
        {selectedDate ? (
          <>
            <h3 className="text-sm font-medium text-bambu-gray mb-3">
              {new Date(selectedDate + 'T12:00:00').toLocaleDateString(undefined, {
                weekday: 'long',
                month: 'long',
                day: 'numeric',
                year: 'numeric'
              })}
            </h3>
            {dayLoading ? (
              <div className="space-y-2">
                {[0, 1, 2].map(i => (
                  <div key={i} className="h-14 rounded-lg bg-bambu-dark-tertiary animate-pulse" />
                ))}
              </div>
            ) : selectedArchives.length > 0 ? (
              <div className="space-y-2 max-h-96 overflow-y-auto">
                {selectedArchives.map(archive => (
                  <div
                    key={archive.id}
                    className="flex items-center gap-3 p-2 rounded-lg hover:bg-bambu-dark-tertiary transition-colors"
                  >
                    {archive.thumbnail_path ? (
                      <img
                        src={api.getArchiveThumbnail(archive.id)}
                        alt=""
                        className="w-12 h-12 rounded object-contain flex-shrink-0"
                      />
                    ) : (
                      <div className="w-12 h-12 rounded bg-bambu-dark-tertiary flex items-center justify-center flex-shrink-0">
                        <span className="text-xs text-bambu-gray">3MF</span>
                      </div>
                    )}
                    <div className="flex-1 min-w-0">
                      <p className="text-sm text-white truncate">
                        {archive.print_name || archive.filename}
                      </p>
                      <div className="flex items-center gap-2 text-xs text-bambu-gray">
                        {(() => {
                          // Use the shared status-badge util so calendar state
                          // labels match the archives grid/list verbatim
                          // (printing, archived, cancelled, stopped, etc. —
                          // not just "Failed" vs "Successful").
                          const badge = getArchiveStatusBadge(archive.status);
                          if (badge) {
                            const color = archive.status === 'printing'
                              ? 'text-bambu-blue'
                              : (isFailureStatus(archive.status) ? 'text-red-400' : 'text-bambu-gray');
                            return <span className={color}>{t(badge.labelKey)}</span>;
                          }
                          return <span className="text-green-700 dark:text-green-400">{t('archives.calendar.successful', 'Successful')}</span>;
                        })()}
                        <span>
                          {(() => {
                            const d = parseUTCDate(archive.created_at);
                            return d ? formatTimeOnly(d, timeFormat) : '';
                          })()}
                        </span>
                      </div>
                      <div className="flex items-center gap-2 text-xs text-bambu-gray mt-0.5">
                        {archive.printer_id && printerMap?.get(archive.printer_id) && (
                          <span className="truncate">{printerMap.get(archive.printer_id)}</span>
                        )}
                        {archive.filament_type && (
                          <span className="truncate">{archive.filament_type}</span>
                        )}
                        {archive.filament_color && (
                          <div className="flex gap-0.5 flex-shrink-0">
                            {archive.filament_color.split(',').map((color, i) => (
                              <div
                                key={i}
                                className="w-3 h-3 rounded-full border border-black/20"
                                style={{ backgroundColor: color }}
                              />
                            ))}
                          </div>
                        )}
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            ) : (
              <p className="text-sm text-bambu-gray">{t('archives.calendar.noPrints', 'No prints on this day')}</p>
            )}
          </>
        ) : (
          <div className="text-center py-8">
            <p className="text-sm text-bambu-gray">{t('archives.calendar.selectDay', 'Select a day to see prints')}</p>
          </div>
        )}
      </div>
    </div>
  );
}
