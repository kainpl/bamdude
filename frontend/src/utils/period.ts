/**
 * A page's date period (Stats, Archives) and the days it covers.
 *
 * The days are LOCAL calendar days (`computeDateRange`): the server cuts them
 * in the zone this browser sends with every request (`X-Client-Timezone`), so
 * a period means the same days here and there.
 */

import { computeDateRange, type TimeframePreset } from './statsDateRange';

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
