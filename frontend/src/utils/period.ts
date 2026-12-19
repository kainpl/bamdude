/**
 * A page's date period (Stats, Archives) and the days it covers.
 *
 * The days are LOCAL calendar days (`computeDateRange`): the server cuts them
 * in the zone this browser sends with every request (`X-Client-Timezone`), so
 * a period means the same days here and there.
 */

import { localDateKey } from './date';
import { computeDateRange, localToday, type TimeframePreset } from './statsDateRange';

export interface PeriodState {
  preset: TimeframePreset;
  dateFrom?: string; // YYYY-MM-DD, a custom range only
  dateTo?: string;
}

export const ALL_TIME: PeriodState = { preset: 'all-time' };

export const PERIOD_PRESETS: TimeframePreset[] = [
  'today', 'this-week', 'this-month',
  'last-7', 'last-30', 'last-90',
  'this-year', 'all-time',
];

/** The days a period covers: a custom range its own dates, a preset its local days. */
export function periodRange(state: PeriodState): { dateFrom?: string; dateTo?: string } {
  if (state.preset === 'custom') return { dateFrom: state.dateFrom, dateTo: state.dateTo };
  return computeDateRange(state.preset);
}

const CALENDAR_DEFAULT_DAYS = 30;
const CALENDAR_MAX_DAYS = 366;

function shiftDay(day: string, offset: number): string {
  const [y, m, d] = day.split('-').map(Number);
  return localDateKey(new Date(y, m - 1, d + offset));
}

/**
 * The days the archive calendar draws for a period: the period itself, ending
 * today when it has no end; the last 30 days when it has no start (All Time);
 * at most a year of days – the last 366 – so the grid stays a calendar.
 */
export function calendarRange(
  range: { dateFrom?: string; dateTo?: string },
  today: string = localToday(),
): { dateFrom: string; dateTo: string } {
  const dateTo = range.dateTo ?? today;
  const earliest = shiftDay(dateTo, -(CALENDAR_MAX_DAYS - 1));
  if (!range.dateFrom) return { dateFrom: shiftDay(dateTo, -(CALENDAR_DEFAULT_DAYS - 1)), dateTo };
  return { dateFrom: range.dateFrom < earliest ? earliest : range.dateFrom, dateTo };
}
