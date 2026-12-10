/**
 * A downtime record: its times corrected in the form, the maintenance tasks
 * ticked from it, «not downtime» with the HMS code's exclusion, and its parts —
 * the stock's act lines with the cost the server counts, the parts noted before
 * the stock shown as history.
 */
import { describe, it, expect, beforeEach, afterEach } from 'vitest';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { Route, Routes } from 'react-router';
import { render } from '../utils';
import { server } from '../mocks/server';
import { DowntimeRecordPage } from '../../pages/DowntimeRecordPage';

const detail = (over: Record<string, unknown> = {}) => ({
  id: 5,
  printer_id: 1,
  printer_name: 'Alpha',
  printer_model: 'P1S',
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
  events: [
    {
      id: 1, kind: 'hms', occurred_at: '2026-12-01T08:00:00', hms_code: '0300_0100_0001_0007',
      hms_text: 'The nozzle seems clogged', archive_id: null, print_name: null, detector: null, photo_id: null,
    },
  ],
  tasks: [
    {
      id: 30, printer_maintenance_id: 13, maintenance_type_name: 'Replace belt', performed_at: '2026-12-01T09:00:00',
      hours_at_maintenance: 10, performed_by_name: 'olena', notes: null,
    },
  ],
  parts: [],
  acts: [],
  parts_cost: 0,
  photos: [],
  ...over,
});

const item = (id: number, name: string) => ({
  id, printer_id: 1, printer_name: 'Alpha', printer_model: 'P1S', maintenance_type_id: id, maintenance_type_name: name,
  maintenance_type_code: null, maintenance_type_icon: null, maintenance_type_wiki_url: null, enabled: true,
  interval_hours: 100, interval_type: 'hours', current_hours: 10, hours_since_maintenance: 90, hours_until_due: 10,
  days_since_maintenance: null, days_until_due: null, is_due: false, is_warning: true, last_performed_at: null,
});

let patches: Record<string, unknown>[];

function renderRecord(record = detail()) {
  window.history.pushState({}, '', '/maintenance/downtime/5');
  server.use(
    http.get('/api/v1/downtime/records/5', () => HttpResponse.json(record)),
    http.get('/api/v1/downtime/causes', () => HttpResponse.json([])),
    http.get('/api/v1/maintenance/printers/1', () =>
      HttpResponse.json({
        printer_id: 1, printer_name: 'Alpha', printer_model: 'P1S', printer_location: null, total_print_hours: 10,
        maintenance_items: [item(11, 'Lubricate rods'), item(12, 'Clean nozzle'), item(13, 'Replace belt')],
        due_count: 0, warning_count: 3,
      })),
    http.patch('/api/v1/downtime/records/5', async ({ request }) => {
      patches.push((await request.json()) as Record<string, unknown>);
      return HttpResponse.json(record);
    }),
  );
  render(
    <Routes>
      <Route path="/maintenance/downtime/:recordId" element={<DowntimeRecordPage />} />
    </Routes>,
  );
}

beforeEach(() => {
  patches = [];
});

afterEach(() => {
  window.history.pushState({}, '', '/');
});

describe('DowntimeRecordPage', () => {
  it('saves a corrected start and sends only what changed', async () => {
    const user = userEvent.setup();
    renderRecord();
    const start = await screen.findByLabelText('Start');
    // A day earlier: before the stored end in every time zone.
    fireEvent.change(start, { target: { value: '2026-11-30T07:30' } });
    await user.click(screen.getByRole('button', { name: 'Save times' }));
    await waitFor(() => expect(patches).toHaveLength(1));
    expect(patches[0]).toEqual({ started_at: new Date('2026-11-30T07:30').toISOString() });
  });

  it('refuses an end before the start in the form', async () => {
    const user = userEvent.setup();
    renderRecord();
    const start = await screen.findByLabelText('Start');
    // A day later: after the stored end in every time zone.
    fireEvent.change(start, { target: { value: '2026-12-02T12:00' } });
    await user.click(screen.getByRole('button', { name: 'Save times' }));
    expect(await screen.findByText('The end is before the start.')).toBeInTheDocument();
    expect(patches).toHaveLength(0);
  });

  it('shows what the triggers saw when a person moved the times', async () => {
    renderRecord(detail({ started_at: '2026-12-01T07:00:00' }));
    expect(await screen.findByTestId('downtime-auto-start')).toBeInTheDocument();
    expect(screen.queryByTestId('downtime-auto-end')).toBeNull();
  });

  it('ticks maintenance tasks done from the record', async () => {
    const user = userEvent.setup();
    let body: Record<string, unknown> | null = null;
    server.use(
      http.post('/api/v1/downtime/records/5/tasks', async ({ request }) => {
        body = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json(detail());
      }),
    );
    renderRecord();
    const tasks = await screen.findByTestId('downtime-tasks');
    // Done in this record already: listed, not offered again.
    expect(within(tasks).getByText('Replace belt')).toBeInTheDocument();
    expect(within(tasks).queryByRole('checkbox', { name: 'Replace belt' })).toBeNull();

    await user.click(await within(tasks).findByRole('checkbox', { name: 'Lubricate rods' }));
    await user.click(within(tasks).getByRole('button', { name: 'Mark done' }));
    await waitFor(() => expect(body).toEqual({ item_ids: [11] }));
  });

  it('marks the record not downtime and excludes its HMS code', async () => {
    const user = userEvent.setup();
    let body: Record<string, unknown> | null = null;
    server.use(
      http.post('/api/v1/downtime/records/5/not-downtime', async ({ request }) => {
        body = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json({ record: detail({ not_downtime: true }), excluded_pattern: '0300010000010007' });
      }),
    );
    renderRecord();
    await user.click(await screen.findByRole('button', { name: 'Not downtime' }));
    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByLabelText('And never open a record for this code again'));
    await user.click(within(dialog).getByRole('button', { name: 'Mark as not downtime' }));
    await waitFor(() => expect(body).toEqual({ value: true, exclude_hms: true }));
  });

  it('deletes the record and goes back to the journal', async () => {
    const user = userEvent.setup();
    let deleted = false;
    server.use(
      http.delete('/api/v1/downtime/records/5', () => {
        deleted = true;
        return HttpResponse.json({ deleted: 1 });
      }),
    );
    renderRecord();
    await user.click(await screen.findByRole('button', { name: 'Delete record' }));
    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: 'Delete' }));
    await waitFor(() => expect(window.location.pathname).toBe('/maintenance/downtime'));
    expect(deleted).toBe(true);
  });

  it('shows the parts through the stock with the cost the server counts, and no add of noted parts', async () => {
    renderRecord(
      detail({
        parts: [{ id: 40, item_id: 3, item_name: 'PTFE tube', unit: 'm', quantity: 0.5, note: 'feed path', created_at: '2026-12-01T09:00:00' }],
        acts: [
          {
            id: 1, item_id: 5, item_name: 'Nozzle Bambu 0.4', unit: 'pcs', batch_id: 3, batch_received_at: '2026-11-20T10:00:00',
            instance_id: 7, instance_code: 'SI-0007', condition: 'new', quantity: -1, amount: -120,
            act_id: 60, act_code: 'SA-0060', act_kind: 'install', occurred_at: '2026-12-01T09:00:00', reversed: false,
          },
          {
            id: 2, item_id: 6, item_name: 'Grease', unit: 'ml', batch_id: 4, batch_received_at: '2026-11-20T10:00:00',
            instance_id: null, instance_code: null, condition: null, quantity: -5, amount: -10,
            act_id: 61, act_code: 'SA-0061', act_kind: 'repair', occurred_at: '2026-12-01T09:10:00', reversed: true,
          },
        ],
        parts_cost: 120,
      }),
    );
    const parts = await screen.findByTestId('downtime-parts');
    expect(within(parts).getByTestId('record-stock-line-1')).toHaveTextContent('SI-0007');
    expect(within(parts).getByTestId('record-stock-line-2')).toHaveTextContent('reversed');
    expect(within(parts).getByTestId('record-parts-cost')).toHaveTextContent('$120.00');
    expect(within(parts).getByTestId('used-part-40')).toHaveTextContent('PTFE tube');
    expect(within(parts).getByRole('button', { name: 'Install' })).toBeInTheDocument();
    expect(within(parts).getByRole('button', { name: 'Write off for a repair' })).toBeInTheDocument();
    expect(within(parts).queryByLabelText('Search the parts')).not.toBeInTheDocument();
  });

  it('reads the record again after one of its acts is reversed', async () => {
    const user = userEvent.setup();
    let recordReads = 0;
    const line = {
      id: 2, item_id: 6, item_name: 'Grease', unit: 'ml', batch_id: 4, batch_received_at: '2026-11-20T10:00:00',
      instance_id: null, instance_code: null, condition: null, quantity: -5, amount: -10,
    };
    const repair = {
      id: 61, code: 'SA-0061', kind: 'repair', occurred_at: '2026-12-01T09:10:00', created_at: '2026-12-01T09:10:00',
      printer_id: 1, printer_name: 'Alpha', downtime_record_id: 5, reverses_act_id: null, reverses_code: null,
      reversed_by_id: null, reversed_by_code: null, supplier: null, recipient: null, note: null, created_by_user_id: 1,
      created_by_name: 'admin', amount: -10, item_names: ['Grease'], moved: false, moved_from: null, reversible: true,
      lines: [line],
    };
    const record = detail({
      acts: [{ ...line, act_id: 61, act_code: 'SA-0061', act_kind: 'repair', occurred_at: '2026-12-01T09:10:00', reversed: false }],
      parts_cost: 10,
    });
    renderRecord(record);
    server.use(
      http.get('/api/v1/downtime/records/5', () => {
        recordReads += 1;
        return HttpResponse.json(record);
      }),
      http.get('/api/v1/spare-parts/acts/61', () => HttpResponse.json(repair)),
      http.post('/api/v1/spare-parts/acts/61/reverse', () =>
        HttpResponse.json({ acts: [{ ...repair, id: 62, code: 'SA-0062', kind: 'reversal', reverses_act_id: 61 }] }),
      ),
    );
    const parts = await screen.findByTestId('downtime-parts');
    await user.click(await within(parts).findByRole('button', { name: 'SA-0061' }));
    const dialog = await screen.findByRole('dialog');
    await user.click(await within(dialog).findByRole('button', { name: 'Reverse' }));
    const before = recordReads;
    await user.click(within(dialog).getByRole('button', { name: 'Reverse the act' }));

    await waitFor(() => expect(recordReads).toBeGreaterThan(before));
  });

  it('offers no HMS exclusion for a record without an HMS event', async () => {
    const user = userEvent.setup();
    renderRecord(detail({ event_kinds: ['maintenance_mode'], events: [] }));
    await user.click(await screen.findByRole('button', { name: 'Not downtime' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).queryByLabelText('And never open a record for this code again')).toBeNull();
  });

  it('names the printer as its own detector', async () => {
    renderRecord(
      detail({
        event_kinds: ['ai_detection'],
        events: [
          {
            id: 2, kind: 'ai_detection', occurred_at: '2026-12-01T08:00:00', hms_code: '03008003',
            hms_text: 'AI: spaghetti', archive_id: null, print_name: null, detector: 'printer', photo_id: null,
          },
        ],
      }),
    );
    expect(await screen.findByText('Detector: The printer itself')).toBeInTheDocument();
  });
});
