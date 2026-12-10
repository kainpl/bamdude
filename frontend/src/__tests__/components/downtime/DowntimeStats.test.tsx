/**
 * The downtime statistics: the period and the grouping go to the server, and the table shows the
 * server's rows and its farm total as they come — nothing is summed here. An unknown figure reads
 * «–»; the repair cost is a column only when the server sends figures. Under it the waits block
 * asks its own figures for the same grouping and period – by reason where the table is by cause.
 */
import { describe, it, expect, beforeEach } from 'vitest';
import { screen, waitFor, within, fireEvent } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { render } from '../../utils';
import { server } from '../../mocks/server';
import { DowntimeStats } from '../../../components/downtime/DowntimeStats';
import type { DowntimeStatsRow, DowntimeWaitStatsRow } from '../../../api/client';

function row(extra: Partial<DowntimeStatsRow>): DowntimeStatsRow {
  return {
    key: 1, label: 'Alpha', failures: 2, downtime_hours: 5.5, planned_hours: 1.25, mttr_hours: 2.13,
    print_hours: 120, mtbf_hours: 60, repair_cost: 40, ...extra,
  };
}

let urls: URL[];
let waitUrls: URL[];
let withCost: boolean;

function waitRow(extra: Partial<DowntimeWaitStatsRow>): DowntimeWaitStatsRow {
  return { key: 1, label: 'Alpha', waits: 3, wait_hours: 2.5, stood_hours: 4.75, ...extra };
}

beforeEach(() => {
  urls = [];
  waitUrls = [];
  withCost = true;
  server.use(
    http.get('/api/v1/downtime/waits/stats', ({ request }) => {
      const url = new URL(request.url);
      waitUrls.push(url);
      const byReason = url.searchParams.get('by') === 'reason';
      return HttpResponse.json({
        rows: byReason
          ? [waitRow({ key: 'plate_not_cleared', label: 'plate_not_cleared', waits: 2, wait_hours: 1.5, stood_hours: null })]
          : [waitRow({})],
        // The server's total — deliberately not the rows' sum.
        total: waitRow({ key: null, label: 'Farm', waits: 9, wait_hours: 6.25, stood_hours: 11.5 }),
      });
    }),
    http.get('/api/v1/downtime/stats', ({ request }) => {
      urls.push(new URL(request.url));
      const cost = (value: number) => (withCost ? value : null);
      return HttpResponse.json({
        rows: [
          row({ repair_cost: cost(40) }),
          row({ key: 2, label: 'Beta', failures: 0, downtime_hours: 1, planned_hours: 1, mttr_hours: null, print_hours: null, mtbf_hours: null, repair_cost: cost(0) }),
        ],
        // The server's total — deliberately not the rows' sum.
        total: row({ key: null, label: 'Farm', failures: 7, downtime_hours: 9.75, planned_hours: 3, mttr_hours: 1.5, print_hours: 300, mtbf_hours: 42.86, repair_cost: cost(99) }),
      });
    }),
  );
});

describe('DowntimeStats', () => {
  it('asks by printer first, then by the grouping and the period chosen', async () => {
    render(<DowntimeStats />);
    await screen.findByTestId('downtime-stats-row-1');
    expect(urls[0].searchParams.get('by')).toBe('printer');
    expect(urls[0].searchParams.has('date_from')).toBe(false);

    fireEvent.change(screen.getByLabelText('Group by'), { target: { value: 'model' } });
    fireEvent.change(screen.getByLabelText('From'), { target: { value: '2026-11-01' } });
    fireEvent.change(screen.getByLabelText('To'), { target: { value: '2026-11-30' } });
    await waitFor(() => {
      const last = urls[urls.length - 1];
      expect(last.searchParams.get('by')).toBe('model');
      expect(last.searchParams.get('date_from')).toBe('2026-11-01');
      expect(last.searchParams.get('date_to')).toBe('2026-11-30');
    });
  });

  it('shows the server’s rows and its total without summing them', async () => {
    render(<DowntimeStats />);
    const alpha = await screen.findByTestId('downtime-stats-row-1');
    expect(within(alpha).getByText('Alpha')).toBeInTheDocument();
    expect(within(alpha).getByText('5.5')).toBeInTheDocument();
    expect(within(alpha).getByText('2.13')).toBeInTheDocument();
    const total = screen.getByTestId('downtime-stats-total');
    expect(within(total).getByText('Farm')).toBeInTheDocument();
    expect(within(total).getByText('7')).toBeInTheDocument();
    expect(within(total).getByText('9.75')).toBeInTheDocument();
    expect(within(total).getByText('42.86')).toBeInTheDocument();
  });

  it('reads an unknown figure as a dash', async () => {
    render(<DowntimeStats />);
    const beta = await screen.findByTestId('downtime-stats-row-2');
    expect(within(beta).getAllByText('–')).toHaveLength(3);
  });

  it('shows the repair cost only when the server sends it', async () => {
    const { unmount } = render(<DowntimeStats />);
    await screen.findByTestId('downtime-stats-row-1');
    expect(screen.getByRole('columnheader', { name: 'Repair cost' })).toBeInTheDocument();
    unmount();

    withCost = false;
    render(<DowntimeStats />);
    await screen.findByTestId('downtime-stats-row-1');
    expect(screen.queryByRole('columnheader', { name: 'Repair cost' })).not.toBeInTheDocument();
  });
});

describe('DowntimeStats – the waits block', () => {
  it('asks the waits for the same period, by reason where the table is by cause', async () => {
    render(<DowntimeStats />);
    await screen.findByTestId('downtime-wait-stats-row-1');
    expect(waitUrls[0].searchParams.get('by')).toBe('printer');

    fireEvent.change(screen.getByLabelText('Group by'), { target: { value: 'cause' } });
    fireEvent.change(screen.getByLabelText('From'), { target: { value: '2026-11-01' } });
    await waitFor(() => {
      const last = waitUrls[waitUrls.length - 1];
      expect(last.searchParams.get('by')).toBe('reason');
      expect(last.searchParams.get('date_from')).toBe('2026-11-01');
    });
    const plate = await screen.findByTestId('downtime-wait-stats-row-plate_not_cleared');
    expect(within(plate).getByText('Plate not cleared')).toBeInTheDocument();
    expect(within(plate).getByText('–')).toBeInTheDocument();
  });

  it('shows the server’s waits total as it comes', async () => {
    render(<DowntimeStats />);
    const total = await screen.findByTestId('downtime-wait-stats-total');
    expect(within(total).getByText('Farm')).toBeInTheDocument();
    expect(within(total).getByText('9')).toBeInTheDocument();
    expect(within(total).getByText('6.25')).toBeInTheDocument();
    expect(within(total).getByText('11.5')).toBeInTheDocument();
  });
});
