/**
 * The downtime journal: a server-paged table with its filters, the bulk cause
 * for the selected rows only, and a manual record that meets an open one.
 */
import { describe, it, expect, beforeEach, afterEach } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { server } from '../mocks/server';
import { DowntimePage } from '../../pages/DowntimePage';

const record = (id: number, over: Record<string, unknown> = {}) => ({
  id,
  printer_id: 1,
  printer_name: 'Alpha',
  state: 'closed',
  started_at: '2026-12-01T08:00:00',
  ended_at: '2026-12-01T10:30:00',
  auto_started_at: '2026-12-01T08:00:00',
  auto_ended_at: '2026-12-01T10:30:00',
  duration_seconds: 9000,
  hours_at_start: 10,
  hours_at_end: 10,
  cause_id: null,
  cause_name: null,
  cause_category: null,
  description: null,
  not_downtime: false,
  opened_by: 'system',
  opened_by_user_id: null,
  handled_by_user_id: null,
  handled_by_chat_id: null,
  handled_by_name: null,
  event_kinds: ['hms'],
  created_at: '2026-12-01T08:00:00',
  updated_at: '2026-12-01T10:30:00',
  ...over,
});

const records = [
  record(1, { state: 'open', ended_at: null, duration_seconds: null, printer_name: 'Alpha' }),
  record(2, { printer_id: 2, printer_name: 'Beta', cause_id: 3, cause_name: 'Clogged nozzle', cause_category: 'hotend', handled_by_name: 'olena' }),
];

const causes = [
  { id: 3, cause_code: 'nozzle_clog', name: 'Clogged nozzle', category: 'hotend', planned: false, sort_order: 0, is_archived: false },
  { id: 4, cause_code: 'scheduled_maintenance', name: 'Scheduled maintenance', category: 'planned', planned: true, sort_order: 0, is_archived: false },
];

const printers = [
  { id: 1, name: 'Alpha', model: 'P1S', is_active: true, archived: false },
  { id: 2, name: 'Beta', model: 'X1C', is_active: true, archived: false },
];

let listUrls: URL[];

beforeEach(() => {
  listUrls = [];
  window.history.pushState({}, '', '/maintenance/downtime');
  server.use(
    http.get('/api/v1/downtime/records', ({ request }) => {
      listUrls.push(new URL(request.url));
      return HttpResponse.json({ items: records, total: records.length });
    }),
    http.get('/api/v1/downtime/causes', () => HttpResponse.json(causes)),
    http.get('/api/v1/downtime/hms-exclusions', () => HttpResponse.json([])),
    http.get('/api/v1/printers/', () => HttpResponse.json(printers)),
  );
});

afterEach(() => {
  window.history.pushState({}, '', '/');
});

describe('DowntimePage – the journal', () => {
  it('orders the printer filter by the numbers in the names', async () => {
    const numbered = [10, 2, 1].map(id => ({ ...printers[0], id, name: `Printer ${id}` }));
    server.use(http.get('/api/v1/printers/', () => HttpResponse.json(numbered)));
    render(<DowntimePage />);
    const options = await screen.findAllByRole('option', { name: /^Printer \d+$/ });
    expect(options.map(option => option.textContent)).toEqual(['Printer 1', 'Printer 2', 'Printer 10']);
  });

  it('lists the records with an open one ongoing and a missing cause said so', async () => {
    render(<DowntimePage />);
    const alpha = await screen.findByTestId('downtime-row-1');
    expect(within(alpha).getByText('Alpha')).toBeInTheDocument();
    expect(within(alpha).getByText('ongoing')).toBeInTheDocument();
    expect(within(alpha).getByText('without cause')).toBeInTheDocument();
    const beta = screen.getByTestId('downtime-row-2');
    expect(within(beta).getByText('Clogged nozzle')).toBeInTheDocument();
    expect(within(beta).getByText('olena')).toBeInTheDocument();
    expect(within(beta).getByText('2h 30m')).toBeInTheDocument();
  });

  it('counts one record in the singular', async () => {
    server.use(
      http.get('/api/v1/downtime/records', () => HttpResponse.json({ items: [records[0]], total: 1 })),
    );
    render(<DowntimePage />);
    await screen.findByTestId('downtime-row-1');
    expect(screen.getByText('1 record')).toBeInTheDocument();
  });

  it('sends the filters to the server', async () => {
    const user = userEvent.setup();
    render(<DowntimePage />);
    await screen.findByTestId('downtime-row-1');

    await user.click(screen.getByLabelText('Without cause only'));
    await waitFor(() => expect(listUrls.at(-1)?.searchParams.get('without_cause')).toBe('true'));

    await user.selectOptions(screen.getByLabelText('State'), 'open');
    await waitFor(() => expect(listUrls.at(-1)?.searchParams.get('state')).toBe('open'));

    await user.selectOptions(screen.getByLabelText('Printer'), '2');
    await waitFor(() => expect(listUrls.at(-1)?.searchParams.get('printer_id')).toBe('2'));

    await user.click(screen.getByLabelText('Show “not downtime”'));
    await waitFor(() => expect(listUrls.at(-1)?.searchParams.get('include_dismissed')).toBe('true'));
    expect(listUrls.at(-1)?.searchParams.get('offset')).toBe('0');
  });

  it('assigns one cause to the selected rows only', async () => {
    const user = userEvent.setup();
    let body: Record<string, unknown> | null = null;
    server.use(
      http.post('/api/v1/downtime/records/bulk-cause', async ({ request }) => {
        body = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json({ updated: 1 });
      }),
    );
    render(<DowntimePage />);
    await screen.findByTestId('downtime-row-2');

    await user.click(screen.getByLabelText('Select the record of Beta'));
    await user.click(screen.getByRole('button', { name: 'Assign cause' }));

    const dialog = await screen.findByRole('dialog');
    await user.selectOptions(within(dialog).getByLabelText('Cause'), '4');
    await user.click(within(dialog).getByRole('button', { name: 'Assign' }));

    await waitFor(() => expect(body).not.toBeNull());
    expect(body).toEqual({ record_ids: [2], cause_id: 4, description: null });
  });

  it('opens the open record when a manual one meets it', async () => {
    const user = userEvent.setup();
    server.use(
      http.post('/api/v1/downtime/records', () =>
        HttpResponse.json(
          { detail: { error: 'record_already_open', message: 'This printer already has an open downtime record', record_id: 77 } },
          { status: 409 },
        )),
    );
    render(<DowntimePage />);
    await screen.findByTestId('downtime-row-1');

    await user.click(screen.getByRole('button', { name: 'New record' }));
    const dialog = await screen.findByRole('dialog');
    await user.selectOptions(within(dialog).getByLabelText('Printer'), '1');
    await user.click(within(dialog).getByRole('button', { name: 'Create' }));

    await waitFor(() => expect(window.location.pathname).toBe('/maintenance/downtime/77'));
  });

  it('puts the waits between the journal and the statistics', async () => {
    render(<DowntimePage />);
    await screen.findByTestId('downtime-row-1');
    expect(screen.getAllByRole('tab').map((tab) => tab.textContent)).toEqual([
      'Journal',
      'Waits',
      'Statistics',
    ]);
  });

  it('leads to Settings → Maintenance for the causes and HMS codes', async () => {
    render(<DowntimePage />);
    await screen.findByTestId('downtime-row-1');
    expect(screen.getByRole('link', { name: 'Causes and HMS codes – in Settings' })).toHaveAttribute(
      'href',
      '/settings?tab=maintenance#card-downtime-causes',
    );
  });
});
