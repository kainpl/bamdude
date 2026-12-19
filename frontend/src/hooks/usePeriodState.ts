import { useEffect, useState } from 'react';
import { ALL_TIME, type PeriodState } from '../utils/period';

function readPeriod(storageKey: string, fallback: PeriodState): PeriodState {
  try {
    const saved = localStorage.getItem(storageKey);
    if (saved) {
      const parsed = JSON.parse(saved);
      if (parsed && typeof parsed.preset === 'string') return parsed as PeriodState;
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
    localStorage.setItem(storageKey, JSON.stringify(period));
  }, [storageKey, period]);
  return [period, setPeriod];
}
