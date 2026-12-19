import { useEffect, useState } from 'react';
import { ALL_TIME, PERIOD_PRESETS, type PeriodState } from '../utils/period';

const DAY = /^\d{4}-\d{2}-\d{2}$/;

function isDay(value: unknown): value is string {
  return typeof value === 'string' && DAY.test(value);
}

/**
 * What another version or a hand edit left in storage: only a preset this
 * page offers, or a custom range whose given ends are real days, is a choice — anything else
 * would ask the server for days it refuses, or for none at all.
 */
function readPeriod(storageKey: string, fallback: PeriodState): PeriodState {
  try {
    const saved = localStorage.getItem(storageKey);
    if (saved) {
      const parsed: unknown = JSON.parse(saved);
      if (parsed && typeof parsed === 'object') {
        const { preset, dateFrom, dateTo } = parsed as Record<string, unknown>;
        // The picker itself writes a custom range with either end still open.
        const open = (day: unknown) => day === undefined || isDay(day);
        if (preset === 'custom' && open(dateFrom) && open(dateTo)) {
          const state: PeriodState = { preset };
          if (isDay(dateFrom)) state.dateFrom = dateFrom;
          if (isDay(dateTo)) state.dateTo = dateTo;
          return state;
        }
        const known = PERIOD_PRESETS.find((p) => p === preset);
        if (known) return { preset: known };
      }
    }
  } catch { /* an unreadable entry is no choice */ }
  return fallback;
}

/** A page's date period, kept in `localStorage` under the page's own key. */
export function usePeriodState(
  storageKey: string,
  fallback: PeriodState = ALL_TIME,
): [PeriodState, (state: PeriodState) => void] {
  const [period, setPeriod] = useState<PeriodState>(() => readPeriod(storageKey, fallback));
  useEffect(() => {
    try {
      localStorage.setItem(storageKey, JSON.stringify(period));
    } catch { /* storage full or disabled: the choice lasts this visit */ }
  }, [storageKey, period]);
  return [period, setPeriod];
}
