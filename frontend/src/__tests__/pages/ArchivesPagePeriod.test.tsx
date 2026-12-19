/**
 * The archive's date period — the picker Stats has, on the list and the calendar.
 *
 * What is asserted is what the server is asked for: the list is filtered and
 * paged there, so a period that only changed the button's label would pass a
 * render check and filter nothing.
 */

import { describe, it, expect, beforeEach } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { server } from '../mocks/server';
import { ArchivesPage } from '../../pages/ArchivesPage';
import { computeDateRange } from '../../utils/statsDateRange';

const archive = {
  id: 1,
  filename: 'Benchy.gcode.3mf',
  print_name: 'Benchy',
  printer_id: 1,
  printer_name: 'X1 Carbon',
  print_time_seconds: 3600,
  filament_used_grams: 10,
  status: 'completed',
  started_at: '2024-01-01T10:00:00Z',
  completed_at: '2024-01-01T11:00:00Z',
  thumbnail_path: null,
  notes: null,
  rating: null,
  project_id: null,
  project_name: null,
  project_color: null,
  print_count: 1,
  tags: '',
  created_at: '2024-01-01T09:00:00Z',
  updated_at: '2024-01-01T11:00:00Z',
  has_f3d: false,
};

let lastQuery: URLSearchParams | null = null;
let aggregateQuery: URLSearchParams | null = null;

beforeEach(() => {
  lastQuery = null;
  aggregateQuery = null;
  localStorage.clear();
  server.use(
    http.get('/api/v1/archives/', ({ request }) => {
      lastQuery = new URL(request.url).searchParams;
      return HttpResponse.json({
        data: [archive],
        meta: { current_page: Number(lastQuery.get('page') ?? 1), per_page: 24, total: 60, last_page: 3 },
      });
    }),
    http.get('/api/v1/statistics/aggregate', ({ request }) => {
      aggregateQuery = new URL(request.url).searchParams;
      return HttpResponse.json({ buckets: [] });
    }),
    http.get('/api/v1/printers/', () => HttpResponse.json([{ id: 1, name: 'X1 Carbon' }])),
    http.get('/api/v1/projects/', () => HttpResponse.json([])),
    http.get('/api/v1/archives/tags', () => HttpResponse.json([])),
  );
});

async function choose(label: string) {
  await userEvent.click(await screen.findByRole('button', { name: /All Time/ }));
  await userEvent.click(screen.getByRole('button', { name: label }));
}

describe('archive period', () => {
  it('asks the list for the period as local days, from the first page', async () => {
    const { dateFrom, dateTo } = computeDateRange('last-7');
    render(<ArchivesPage />);
    await screen.findByText('Benchy');

    await choose('Last 7 Days');

    await waitFor(() => {
      expect(lastQuery?.get('date_from')).toBe(dateFrom);
      expect(lastQuery?.get('date_to')).toBe(dateTo);
      expect(lastQuery?.get('page')).toBe('1');
    });
  });

  it('keeps the choice for the next visit', async () => {
    const { dateFrom } = computeDateRange('last-30');
    const first = render(<ArchivesPage />);
    await screen.findByText('Benchy');
    await choose('Last 30 Days');
    await waitFor(() => expect(lastQuery?.get('date_from')).toBe(dateFrom));
    first.unmount();

    expect(JSON.parse(localStorage.getItem('archivePeriod') ?? '{}').preset).toBe('last-30');
    lastQuery = null;
    render(<ArchivesPage />);
    await waitFor(() => expect(lastQuery?.get('date_from')).toBe(dateFrom));
  });

  it('is cleared with the other filters', async () => {
    render(<ArchivesPage />);
    await screen.findByText('Benchy');
    await choose('Last 7 Days');
    await waitFor(() => expect(lastQuery?.get('date_from')).toBeTruthy());

    await userEvent.click(screen.getByRole('button', { name: /Reset/ }));

    await waitFor(() => expect(lastQuery?.get('date_from')).toBeNull());
    expect(screen.getByRole('button', { name: /All Time/ })).toBeInTheDocument();
  });

  it('shows the chosen period on the calendar', async () => {
    localStorage.setItem('archivePeriod', JSON.stringify({ preset: 'last-7' }));
    const { dateFrom, dateTo } = computeDateRange('last-7');
    render(<ArchivesPage />);
    await screen.findByText('Benchy');

    await userEvent.click(screen.getByRole('button', { name: 'Calendar' }));

    await waitFor(() => {
      expect(aggregateQuery?.get('date_from')).toBe(dateFrom);
      expect(aggregateQuery?.get('date_to')).toBe(dateTo);
    });
  });

  it('opens the calendar on the last 30 days when the period is All Time', async () => {
    const { dateFrom } = computeDateRange('last-30');
    render(<ArchivesPage />);
    await screen.findByText('Benchy');

    await userEvent.click(screen.getByRole('button', { name: 'Calendar' }));

    await waitFor(() => expect(aggregateQuery?.get('date_from')).toBe(dateFrom));
  });
});
