/**
 * A person's own downtime record. Opened from the printer's own maintenance reminder it comes
 * prefilled — the printer fixed, the planned cause, the reminder's text — and sends the reminder's
 * code, which the server turns into the record's first event.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render } from '../../utils';
import { server } from '../../mocks/server';
import { ManualRecordModal } from '../../../components/downtime/ManualRecordModal';

let created: Record<string, unknown>[];

beforeEach(() => {
  created = [];
  server.use(
    http.get('/api/v1/downtime/causes', () =>
      HttpResponse.json([
        { id: 9, cause_code: 'planned_maintenance', name: 'Planned maintenance', category: 'planned', planned: true, sort_order: 0, is_archived: false },
      ])),
    http.post('/api/v1/downtime/records', async ({ request }) => {
      created.push((await request.json()) as Record<string, unknown>);
      return HttpResponse.json({ id: 77 }, { status: 201 });
    }),
  );
});

describe('ManualRecordModal', () => {
  it('opened from a reminder keeps its printer and sends the reminder', async () => {
    const onCreated = vi.fn();
    render(
      <ManualRecordModal
        printers={[]}
        initial={{
          printerId: 4,
          printerName: 'Alpha',
          causeId: 9,
          description: 'Carbon rods need cleaning now.',
          reminderCode: '0501040000030001',
        }}
        onClose={() => {}}
        onCreated={onCreated}
        onAlreadyOpen={() => {}}
      />,
    );

    expect(screen.getByText('Alpha')).toBeInTheDocument();
    expect(screen.queryByRole('combobox', { name: 'Printer' })).not.toBeInTheDocument();
    await waitFor(() => expect(screen.getByLabelText('Cause')).toHaveValue('9'));
    expect(screen.getByLabelText('Description')).toHaveValue('Carbon rods need cleaning now.');
    await userEvent.click(screen.getByRole('button', { name: 'Create' }));

    await waitFor(() => expect(onCreated).toHaveBeenCalled());
    expect(created[0]).toMatchObject({
      printer_id: 4,
      cause_id: 9,
      description: 'Carbon rods need cleaning now.',
      reminder_code: '0501040000030001',
      ended_at: null,
    });
  });

  it('without a reminder sends none', async () => {
    render(
      <ManualRecordModal
        printers={[{ id: 4, name: 'Alpha', archived: false } as never]}
        onClose={() => {}}
        onCreated={() => {}}
        onAlreadyOpen={() => {}}
      />,
    );

    await userEvent.selectOptions(screen.getByLabelText('Printer'), '4');
    await userEvent.click(screen.getByRole('button', { name: 'Create' }));

    await waitFor(() => expect(created).toHaveLength(1));
    expect(created[0]).not.toHaveProperty('reminder_code');
  });
});
