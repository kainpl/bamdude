import { useMemo, useRef, useState, useEffect } from 'react';
import { useTranslation } from 'react-i18next';

import { localDateKey, weekdayShortLabels } from '../utils/date';

interface PrintCalendarProps {
  /**
   * Prints per local day, keyed `YYYY-MM-DD`.
   *
   * ⚠️ Counted by the server now. This used to receive every print's timestamp
   * and count them here — which meant the calendar could only ever draw the
   * prints that fitted in one truncated download.
   */
  dayCounts: Record<string, number>;
  /** First and last day of the selected range, local `YYYY-MM-DD`. Without them the
   *  calendar ends today; without a start it rolls `months` back from its end. */
  dateFrom?: string;
  dateTo?: string;
  months?: number; // Rolling window when no start is selected (default 3)
}

export function PrintCalendar({ dayCounts, dateFrom, dateTo, months = 3 }: PrintCalendarProps) {
  const { t, i18n } = useTranslation();
  // Month and weekday names in the UI language, not the browser's.
  const locale = i18n.language;
  const containerRef = useRef<HTMLDivElement>(null);
  const [containerWidth, setContainerWidth] = useState(0);

  // Measure container width
  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;

    const observer = new ResizeObserver((entries) => {
      const width = entries[0]?.contentRect.width || 0;
      setContainerWidth(width);
    });

    observer.observe(container);
    return () => observer.disconnect();
  }, []);

  const { weeks, monthLabels, printCounts } = useMemo(() => {
    // Already bucketed by local day upstream, which is what keeps an evening
    // print in a negative-UTC-offset region (e.g. CDT) out of "tomorrow's"
    // cell while its label renders as today (#1446).
    const counts = dayCounts;

    // The selected range, not always the months before today: a range in the past
    // drew today's window and left its own prints out (upstream #3695). Local days
    // are walked at noon, so a zone whose DST skips midnight still steps one day.
    const endDate = dateTo ? new Date(dateTo + 'T12:00:00') : new Date();
    endDate.setHours(12, 0, 0, 0);
    const startDate = dateFrom ? new Date(dateFrom + 'T12:00:00') : new Date(endDate);
    if (!dateFrom) startDate.setMonth(startDate.getMonth() - months);

    const weeks: Date[][] = [];
    const monthLabels: { month: string; weekIndex: number }[] = [];
    let currentWeek: Date[] = [];
    let lastMonth = -1;

    const current = new Date(startDate);
    current.setDate(current.getDate() - current.getDay()); // Align the first column to Sunday
    let weekIndex = 0;

    while (current <= endDate) {
      if (current.getDay() === 0 && currentWeek.length > 0) {
        weeks.push(currentWeek);
        currentWeek = [];
        weekIndex++;
      }

      // Month labels: a selected range is labelled from its own first day, not the Sunday before it
      if ((!dateFrom || current >= startDate) && current.getMonth() !== lastMonth) {
        monthLabels.push({
          month: current.toLocaleDateString(locale, { month: 'short' }),
          weekIndex,
        });
        lastMonth = current.getMonth();
      }

      currentWeek.push(new Date(current));
      current.setDate(current.getDate() + 1);
    }

    if (currentWeek.length > 0) {
      weeks.push(currentWeek);
    }

    return { weeks, monthLabels, printCounts: counts };
  }, [dayCounts, dateFrom, dateTo, months, locale]);

  const maxCount = Math.max(1, ...Object.values(printCounts));

  const getColor = (count: number) => {
    if (count === 0) return 'bg-bambu-dark';
    const intensity = count / maxCount;
    if (intensity <= 0.25) return 'bg-bambu-green/30';
    if (intensity <= 0.5) return 'bg-bambu-green/50';
    if (intensity <= 0.75) return 'bg-bambu-green/75';
    return 'bg-bambu-green';
  };

  // The grid's rows run Sunday to Saturday (a week starts on getDay() === 0).
  const dayLabels = weekdayShortLabels(locale, 'sunday');

  // Calculate cell size based on container width
  const numWeeks = weeks.length;
  const dayLabelWidth = 32; // Space for day labels (Mon, Wed, Fri)
  const gap = 2; // Gap between cells
  const availableWidth = containerWidth - dayLabelWidth - 16; // 16px padding
  const calculatedCellSize = numWeeks > 0 ? Math.floor((availableWidth - (numWeeks - 1) * gap) / numWeeks) : 12;

  // Clamp cell size between 8 and 20 pixels
  const cellSize = Math.max(8, Math.min(20, calculatedCellSize));
  const fontSize = cellSize <= 10 ? 10 : 12;
  // A partial first month may share a column with the following month: its label goes.
  const visibleMonthLabels = monthLabels.filter(({ weekIndex }, i) => {
    const next = monthLabels[i + 1];
    return !next || (next.weekIndex - weekIndex) * (cellSize + gap) >= 24;
  });

  return (
    // A long range is wider than the widget at the smallest cell: it scrolls sideways.
    <div ref={containerRef} className="w-full overflow-x-auto">
      {containerWidth > 0 && (
        <div className="w-max mx-auto">
          {/* Month labels, each in the grid column of its first week */}
          <div
            data-testid="print-calendar-months"
            className="grid mb-1"
            style={{ marginLeft: dayLabelWidth + 4, gridAutoColumns: cellSize, columnGap: gap }}
          >
            {visibleMonthLabels.map(({ month, weekIndex }) => (
              <div key={weekIndex} className="text-bambu-gray" style={{ fontSize, gridColumn: weekIndex + 1 }}>
                {month}
              </div>
            ))}
          </div>

          <div className="flex" style={{ gap }}>
            {/* Day labels */}
            <div className="flex flex-col" style={{ gap, marginRight: 4, width: dayLabelWidth }}>
              {dayLabels.map((day, i) => (
                <div
                  key={day}
                  className="text-bambu-gray flex items-center"
                  style={{
                    width: dayLabelWidth,
                    height: cellSize,
                    fontSize,
                    visibility: i % 2 === 1 ? 'visible' : 'hidden',
                  }}
                >
                  {day}
                </div>
              ))}
            </div>

            {/* Calendar grid */}
            {weeks.map((week, weekIdx) => (
              <div key={weekIdx} className="flex flex-col" style={{ gap }}>
                {[0, 1, 2, 3, 4, 5, 6].map((dayOfWeek) => {
                  const day = week.find((d) => d.getDay() === dayOfWeek);
                  if (!day) {
                    return (
                      <div
                        key={dayOfWeek}
                        style={{ width: cellSize, height: cellSize }}
                      />
                    );
                  }

                  // Keep lookup + "today" comparison on the same local-tz
                  // axis as the buckets — toISOString() would shift these
                  // cells to UTC and break the join (#1446).
                  const dateStr = localDateKey(day);
                  const count = printCounts[dateStr] || 0;
                  const isToday = dateStr === localDateKey(new Date());

                  return (
                    <div
                      key={dayOfWeek}
                      className={`rounded-sm ${getColor(count)} ${isToday ? 'ring-1 ring-white' : ''}`}
                      style={{ width: cellSize, height: cellSize }}
                      data-hint={`${day.toLocaleDateString(locale)}: ${t('stats.printsCount', { count })}`}
                    />
                  );
                })}
              </div>
            ))}
          </div>

          {/* Legend */}
          <div className="flex items-center gap-2 mt-3 text-bambu-gray" style={{ fontSize }}>
            <span>{t('stats.legendLess')}</span>
            <div className="flex" style={{ gap }}>
              <div className="rounded-sm bg-bambu-dark" style={{ width: cellSize, height: cellSize }} />
              <div className="rounded-sm bg-bambu-green/30" style={{ width: cellSize, height: cellSize }} />
              <div className="rounded-sm bg-bambu-green/50" style={{ width: cellSize, height: cellSize }} />
              <div className="rounded-sm bg-bambu-green/75" style={{ width: cellSize, height: cellSize }} />
              <div className="rounded-sm bg-bambu-green" style={{ width: cellSize, height: cellSize }} />
            </div>
            <span>{t('stats.legendMore')}</span>
          </div>
        </div>
      )}
    </div>
  );
}
