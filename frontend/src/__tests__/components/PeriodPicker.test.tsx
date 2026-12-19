/**
 * The period picker Stats and Archives share.
 *
 * The dates it hands out are LOCAL calendar days: the server cuts them in the
 * zone this browser sends (`X-Client-Timezone`). Half an hour after local
 * midnight on the 1st, east of UTC, the UTC date is still the 30th — a picker
 * that built its days from UTC would open «This month» on the previous month.
 */

import { useState } from 'react';
import { describe, it, expect, vi, afterEach } from 'vitest';
import { fireEvent, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { render } from '../utils';
import { PeriodPicker } from '../../components/PeriodPicker';
import { calendarRange, periodRange, type PeriodState } from '../../utils/period';

afterEach(() => {
  vi.useRealTimers();
});

describe('PeriodPicker', () => {
  it('hands out a preset and its local days', async () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date(2026, 11, 1, 0, 30));
    const onChange = vi.fn();
    render(<PeriodPicker value={{ preset: 'all-time' }} onChange={onChange} />);

    await userEvent.click(screen.getByRole('button', { name: /All Time/ }));
    await userEvent.click(screen.getByRole('button', { name: 'This Month' }));

    expect(onChange).toHaveBeenCalledWith({ preset: 'this-month' });
    expect(periodRange({ preset: 'this-month' })).toEqual({ dateFrom: '2026-12-01', dateTo: '2026-12-01' });
  });

  it('keeps a custom range as its own dates', async () => {
    const changes = vi.fn<(state: PeriodState) => void>();
    function Harness() {
      const [value, setValue] = useState<PeriodState>({ preset: 'all-time' });
      return (
        <PeriodPicker
          value={value}
          onChange={(next) => {
            changes(next);
            setValue(next);
          }}
        />
      );
    }
    render(<Harness />);

    await userEvent.click(screen.getByRole('button', { name: /All Time/ }));
    await userEvent.click(screen.getByRole('button', { name: 'Custom Range' }));
    fireEvent.change(screen.getByLabelText('From'), { target: { value: '2026-03-02' } });
    fireEvent.change(screen.getByLabelText('To'), { target: { value: '2026-03-09' } });

    const seen = changes.mock.lastCall![0];
    expect(seen.preset).toBe('custom');
    expect(periodRange(seen)).toEqual({ dateFrom: '2026-03-02', dateTo: '2026-03-09' });
  });

  it('reads All Time as no dates at all', () => {
    expect(periodRange({ preset: 'all-time' })).toEqual({ dateFrom: undefined, dateTo: undefined });
  });
});

describe('calendarRange', () => {
  it('is the period when it has one', () => {
    expect(calendarRange({ dateFrom: '2026-03-02', dateTo: '2026-03-08' }, '2026-12-19')).toEqual({
      dateFrom: '2026-03-02',
      dateTo: '2026-03-08',
    });
  });

  it('is the last 30 days without one', () => {
    expect(calendarRange({}, '2026-03-10')).toEqual({ dateFrom: '2026-02-09', dateTo: '2026-03-10' });
  });

  it('runs to today when the period has no end, and back 30 days when it has no start', () => {
    expect(calendarRange({ dateFrom: '2026-12-01' }, '2026-12-19')).toEqual({ dateFrom: '2026-12-01', dateTo: '2026-12-19' });
    expect(calendarRange({ dateTo: '2026-03-10' }, '2026-12-19')).toEqual({ dateFrom: '2026-02-09', dateTo: '2026-03-10' });
  });

  it('keeps at most a year of days – the last 366', () => {
    expect(calendarRange({ dateFrom: '2020-01-01', dateTo: '2026-12-19' }, '2026-12-19')).toEqual({
      dateFrom: '2025-12-19',
      dateTo: '2026-12-19',
    });
  });
});
