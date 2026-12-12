/**
 * The activity calendar draws the selected dates (upstream #3695).
 *
 * It always drew the months before today, so a range in the past showed today's
 * window and left its own prints out. A range is drawn from the Sunday of its
 * first week to its last day; without a start it rolls `months` back from its
 * end; without either it ends today.
 */
import { render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { PrintCalendar } from '../../components/PrintCalendar';

const originalObserver = globalThis.ResizeObserver;

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] });
  vi.setSystemTime(new Date(2024, 2, 15, 12));
  // jsdom lays nothing out: report a width so the calendar draws its cells.
  globalThis.ResizeObserver = class implements ResizeObserver {
    private callback: ResizeObserverCallback;
    constructor(callback: ResizeObserverCallback) {
      this.callback = callback;
    }
    disconnect() {}
    unobserve() {}
    observe(target: Element) {
      this.callback([{ target, contentRect: new DOMRect(0, 0, 800, 200) } as ResizeObserverEntry], this);
    }
  };
});

afterEach(() => {
  globalThis.ResizeObserver = originalObserver;
  vi.useRealTimers();
});

function cells(container: HTMLElement) {
  return Array.from(container.querySelectorAll<HTMLElement>('[data-hint]')).map((cell) => cell.dataset.hint ?? '');
}

function days(first: Date, last: Date) {
  const out: string[] = [];
  for (const day = new Date(first); day <= last; day.setDate(day.getDate() + 1)) {
    out.push(day.toLocaleDateString('en'));
  }
  return out;
}

function expectBounds(container: HTMLElement, first: Date, last: Date) {
  expect(cells(container).map((hint) => hint.split(':')[0])).toEqual(days(first, last));
}

function monthLabels() {
  return Array.from(screen.getByTestId('print-calendar-months').children).map((label) => label.textContent);
}

describe('PrintCalendar range', () => {
  it('draws the prints of a range in the past', () => {
    const { container } = render(
      <PrintCalendar dayCounts={{ '2023-02-10': 3 }} dateFrom="2023-02-01" dateTo="2023-03-01" />,
    );
    expect(cells(container)).toContain(`${new Date(2023, 1, 10).toLocaleDateString('en')}: 3 prints`);
    expectBounds(container, new Date(2023, 0, 29), new Date(2023, 2, 1));
  });

  it('shows the selected months through the last day, including leap day', () => {
    const { container } = render(<PrintCalendar dayCounts={{}} dateFrom="2023-08-30" dateTo="2024-02-29" />);
    expectBounds(container, new Date(2023, 7, 27), new Date(2024, 1, 29));
  });

  it('continues to today when only a start is selected', () => {
    const { container } = render(<PrintCalendar dayCounts={{}} dateFrom="2024-01-01" />);
    expectBounds(container, new Date(2023, 11, 31), new Date(2024, 2, 15));
  });

  it('ends the rolling window on the selected day when only an end is set', () => {
    const { container } = render(<PrintCalendar dayCounts={{}} dateTo="2024-01-08" months={6} />);
    expectBounds(container, new Date(2023, 6, 2), new Date(2024, 0, 8));
  });

  it('keeps the rolling window through today without a range', () => {
    const { container } = render(<PrintCalendar dayCounts={{}} months={6} />);
    expectBounds(container, new Date(2023, 8, 10), new Date(2024, 2, 15));
  });

  it('labels only the months of the selected range, not the Sunday before it', () => {
    // The first column starts on Sunday 31 December.
    render(<PrintCalendar dayCounts={{}} dateFrom="2024-01-01" dateTo="2024-01-08" />);
    expect(monthLabels()).toEqual(['Jan']);
  });

  it('drops the label of a partial first month that shares a column with the next', () => {
    // 30 January and 1 February fall in the same week.
    render(<PrintCalendar dayCounts={{}} dateFrom="2024-01-30" dateTo="2024-03-31" />);
    expect(monthLabels()).toEqual(['Feb', 'Mar']);
  });
});
