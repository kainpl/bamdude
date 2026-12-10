/**
 * The parts used in a downtime record: the picker offers what fits the
 * record's printer first, asks once to add the model when another part is
 * taken, and a row goes out only with a quantity above zero.
 */
import { describe, it, expect, beforeEach } from 'vitest';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { server } from '../mocks/server';
import { UsedPartsEditor } from '../../components/downtime/UsedPartsEditor';
import type { DowntimeRecordDetail } from '../../api/client';

const item = (id: number, name: string, models: string[], compatible: boolean) => ({
  id, group_id: 1, group_name: 'Nozzle', unit: 'pcs', installable: false, name, manufacturer: 'Bambu',
  values: [], models, universal: models.length === 0, compatible, part_number: null, purchase_url: null,
  shelf_location: null, min_quantity: null, note: null, is_archived: false,
});

// As the server sends them for P1S: compatible and universal first.
const items = [
  item(2, 'Nozzle P1S', ['P1S'], true),
  item(3, 'PTFE tube', [], true),
  item(1, 'Nozzle X1C', ['X1C'], false),
];

const record = {
  id: 5, printer_id: 1, printer_name: 'Alpha', printer_model: 'P1S', state: 'closed',
  started_at: '2026-12-01T08:00:00', ended_at: '2026-12-01T10:30:00', auto_started_at: null, auto_ended_at: null,
  duration_seconds: 9000, hours_at_start: 10, hours_at_end: 10, cause_id: null, cause_name: null, cause_category: null,
  description: null, not_downtime: false, opened_by: 'user', opened_by_user_id: 1, handled_by_user_id: 1,
  handled_by_chat_id: null, handled_by_name: 'admin', event_kinds: [], created_at: '2026-12-01T08:00:00',
  updated_at: '2026-12-01T10:30:00', events: [], tasks: [], photos: [],
  parts: [{ id: 40, item_id: 3, item_name: 'PTFE tube', unit: 'm', quantity: 0.5, note: 'feed path', created_at: '2026-12-01T09:00:00' }],
  acts: [], parts_cost: 0,
} as DowntimeRecordDetail;

let itemQueries: URL[];
let patches: Record<string, unknown>[];
let posts: Record<string, unknown>[];
let removed: number[];

beforeEach(() => {
  itemQueries = [];
  patches = [];
  posts = [];
  removed = [];
  server.use(
    http.get('/api/v1/spare-parts/items', ({ request }) => {
      itemQueries.push(new URL(request.url));
      return HttpResponse.json(items);
    }),
    http.patch('/api/v1/spare-parts/items/:id', async ({ request, params }) => {
      patches.push({ id: Number(params.id), ...((await request.json()) as Record<string, unknown>) });
      return HttpResponse.json(item(1, 'Nozzle X1C', ['X1C', 'P1S'], true));
    }),
    http.post('/api/v1/downtime/records/5/parts', async ({ request }) => {
      posts.push((await request.json()) as Record<string, unknown>);
      return HttpResponse.json(record);
    }),
    http.delete('/api/v1/downtime/records/5/parts/:partId', ({ params }) => {
      removed.push(Number(params.partId));
      return HttpResponse.json({ ...record, parts: [] });
    }),
  );
});

function renderEditor() {
  render(<UsedPartsEditor record={record} canEdit onChanged={() => {}} />);
}

describe('UsedPartsEditor', () => {
  it('lists the parts used and removes one', async () => {
    const user = userEvent.setup();
    renderEditor();
    const row = screen.getByTestId('used-part-40');
    expect(within(row).getByText('PTFE tube')).toBeInTheDocument();
    expect(within(row).getByText('feed path')).toBeInTheDocument();
    await user.click(within(row).getByRole('button', { name: 'Remove PTFE tube' }));
    await waitFor(() => expect(removed).toEqual([40]));
  });

  it('offers what fits the printer model first', async () => {
    renderEditor();
    const fits = await screen.findByTestId('spare-part-options-fit');
    expect(within(fits).getAllByRole('button').map((b) => b.textContent)).toEqual(['Nozzle P1S', 'PTFE tube']);
    const others = screen.getByTestId('spare-part-options-other');
    expect(within(others).getAllByRole('button').map((b) => b.textContent)).toEqual(['Nozzle X1C']);
    expect(itemQueries[0].searchParams.get('printer_model')).toBe('P1S');
  });

  it('asks once to add the model for another part and patches nothing on no', async () => {
    const user = userEvent.setup();
    renderEditor();
    await user.click(await screen.findByRole('button', { name: 'Nozzle X1C' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('Add P1S to the models Nozzle X1C fits?')).toBeInTheDocument();
    await user.click(within(dialog).getByRole('button', { name: 'No' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(patches).toEqual([]);
    // The part is taken all the same.
    expect(screen.getByTestId('spare-part-chosen')).toHaveTextContent('Nozzle X1C');
  });

  it('adds the model on yes', async () => {
    const user = userEvent.setup();
    renderEditor();
    await user.click(await screen.findByRole('button', { name: 'Nozzle X1C' }));
    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: 'Add' }));
    await waitFor(() => expect(patches).toEqual([{ id: 1, models: ['X1C', 'P1S'] }]));
  });

  it('sends a part only with a quantity above zero', async () => {
    const user = userEvent.setup();
    renderEditor();
    await user.click(await screen.findByRole('button', { name: 'Nozzle P1S' }));
    const quantity = screen.getByLabelText('Quantity');
    fireEvent.change(quantity, { target: { value: '0' } });
    await user.click(screen.getByRole('button', { name: 'Add part' }));
    expect(await screen.findByText('The quantity must be above zero.')).toBeInTheDocument();
    expect(posts).toEqual([]);

    fireEvent.change(quantity, { target: { value: '2' } });
    await user.click(screen.getByRole('button', { name: 'Add part' }));
    await waitFor(() => expect(posts).toEqual([{ item_id: 2, quantity: 2, note: null }]));
  });
});
