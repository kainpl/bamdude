/**
 * The act journal and one act: the server filters by kind and pages; a row opens the act with its
 * lines. «Reverse» is offered only with the manage right and only for an act the server says can be
 * reversed now; it sends the note the person wrote. A move reads as one, with the printer it came from.
 */
import { describe, it, expect, beforeEach } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render } from '../../utils';
import { server } from '../../mocks/server';
import { ActModal } from '../../../components/spare-parts/ActModal';
import { ActsJournal } from '../../../components/spare-parts/ActsJournal';
import type { SparePartAct, SparePartActDetail } from '../../../api/client';

const receipt: SparePartAct = {
  id: 42, code: 'SA-0042', kind: 'receipt', occurred_at: '2026-12-01T10:00:00', created_at: '2026-12-01T10:00:00',
  printer_id: null, printer_name: '', downtime_record_id: null, reverses_act_id: null, reverses_code: null,
  reversed_by_id: null, reversed_by_code: null, supplier: 'Parts shop', recipient: null, note: 'first batch',
  created_by_user_id: 1, created_by_name: 'admin', amount: 240, item_names: ['Nozzle Bambu 0.4'], moved: false,
  moved_from: null,
};
const returned: SparePartAct = {
  ...receipt, id: 43, code: 'SA-0043', kind: 'return', printer_id: 1, printer_name: 'Alpha', downtime_record_id: 9,
  supplier: null, note: null, amount: null,
};

const moved: SparePartAct = {
  ...receipt, id: 45, code: 'SA-0045', kind: 'install', printer_id: 2, printer_name: 'Beta', supplier: null, note: null,
  amount: null, moved: true, moved_from: 'Alpha',
};

function detailOf(act: SparePartAct, reversible = act.kind === 'receipt'): SparePartActDetail {
  return {
    ...act,
    reversible,
    lines: [
      {
        id: 1, item_id: 5, item_name: 'Nozzle Bambu 0.4', unit: 'pcs', batch_id: 3, batch_received_at: '2026-12-01T10:00:00',
        instance_id: 7, instance_code: 'SI-0007', condition: 'new', quantity: 1, amount: 120,
      },
    ],
  };
}

let actUrls: URL[];
let reversals: Record<string, unknown>[];

function asUser(permissions: string[]) {
  server.use(
    http.get('/api/v1/auth/status', () => HttpResponse.json({ auth_enabled: true, requires_setup: false })),
    http.get('/api/v1/auth/me', () =>
      HttpResponse.json({
        id: 7, username: 'storekeeper', role: 'user', is_active: true, is_admin: false,
        groups: [{ id: 9, name: 'Stores' }], permissions, created_at: '2026-01-01T00:00:00Z',
      }),
    ),
  );
}

beforeEach(() => {
  actUrls = [];
  reversals = [];
  server.use(
    http.get('/api/v1/spare-parts/acts', ({ request }) => {
      const url = new URL(request.url);
      actUrls.push(url);
      const kind = url.searchParams.get('kind');
      const items = kind === 'receipt' ? [receipt] : [moved, returned, receipt];
      return HttpResponse.json({ items, total: items.length });
    }),
    http.get('/api/v1/spare-parts/acts/42', () => HttpResponse.json(detailOf(receipt))),
    http.get('/api/v1/spare-parts/acts/43', () => HttpResponse.json(detailOf(returned))),
    http.get('/api/v1/spare-parts/acts/44', () => HttpResponse.json(detailOf({ ...receipt, id: 44, code: 'SA-0044' }, false))),
    http.get('/api/v1/spare-parts/acts/45', () => HttpResponse.json(detailOf(moved))),
    http.get('/api/v1/spare-parts/acts/46', () => HttpResponse.json(detailOf({ ...moved, id: 46, code: 'SA-0046', moved_from: null }))),
    http.post('/api/v1/spare-parts/acts/42/reverse', async ({ request }) => {
      reversals.push((await request.json()) as Record<string, unknown>);
      return HttpResponse.json({ acts: [{ ...receipt, id: 44, code: 'SA-0044', kind: 'reversal', reverses_act_id: 42 }] });
    }),
  );
});

describe('ActsJournal and ActModal', () => {
  it('asks the server for one kind and opens an act with its lines', async () => {
    asUser(['spare_parts:read']);
    const user = userEvent.setup();
    render(<ActsJournal />);
    expect(await screen.findByTestId('spare-part-act-43')).toHaveTextContent('Alpha');
    await user.selectOptions(screen.getByLabelText('Kind'), 'receipt');
    await waitFor(() => expect(actUrls.at(-1)?.searchParams.get('kind')).toBe('receipt'));
    await waitFor(() => expect(screen.queryByTestId('spare-part-act-43')).not.toBeInTheDocument());

    await user.click(screen.getByRole('button', { name: 'SA-0042' }));
    const dialog = await screen.findByRole('dialog');
    const line = await within(dialog).findByTestId('spare-part-act-line-1');
    expect(line).toHaveTextContent('Nozzle Bambu 0.4');
    expect(line).toHaveTextContent('SI-0007');
    expect(within(dialog).getByText('Parts shop')).toBeInTheDocument();
  });

  it('sends a reversal with its note when the person may manage the stock', async () => {
    asUser(['spare_parts:read', 'spare_parts:update', 'spare_parts:manage']);
    const user = userEvent.setup();
    render(<ActsJournal />);
    await user.click(await screen.findByRole('button', { name: 'SA-0042' }));
    const dialog = await screen.findByRole('dialog');
    await user.click(await within(dialog).findByRole('button', { name: 'Reverse' }));
    await user.type(within(dialog).getByLabelText('Why the act is reversed'), 'wrong price');
    await user.click(within(dialog).getByRole('button', { name: 'Reverse the act' }));
    await waitFor(() => expect(reversals).toEqual([{ note: 'wrong price' }]));
  });

  it('offers no reversal without the manage right', async () => {
    asUser(['spare_parts:read', 'spare_parts:update']);
    const user = userEvent.setup();
    render(<ActsJournal />);
    await user.click(await screen.findByRole('button', { name: 'SA-0042' }));
    const dialog = await screen.findByRole('dialog');
    await within(dialog).findByTestId('spare-part-act-line-1');
    expect(within(dialog).queryByRole('button', { name: 'Reverse' })).not.toBeInTheDocument();
  });

  it('offers no reversal for an act that cannot be reversed', async () => {
    asUser(['spare_parts:read', 'spare_parts:update', 'spare_parts:manage']);
    const user = userEvent.setup();
    render(<ActsJournal />);
    await user.click(await screen.findByRole('button', { name: 'SA-0043' }));
    const dialog = await screen.findByRole('dialog');
    await within(dialog).findByTestId('spare-part-act-line-1');
    expect(within(dialog).getByRole('link', { name: /downtime record/i })).toHaveAttribute('href', '/maintenance/downtime/9');
    expect(within(dialog).queryByRole('button', { name: 'Reverse' })).not.toBeInTheDocument();
  });

  it('offers no reversal for an act whose effect the server no longer finds', async () => {
    asUser(['spare_parts:read', 'spare_parts:update', 'spare_parts:manage']);
    render(<ActModal actId={44} onClose={() => {}} />);
    const dialog = await screen.findByRole('dialog');
    await within(dialog).findByTestId('spare-part-act-line-1');
    expect(within(dialog).queryByRole('button', { name: 'Reverse' })).not.toBeInTheDocument();
  });

  it('reads a move as one, with the printer the part came from', async () => {
    asUser(['spare_parts:read']);
    const user = userEvent.setup();
    render(<ActsJournal />);
    const row = await screen.findByTestId('spare-part-act-45');
    expect(row).toHaveTextContent('Move');
    expect(row).not.toHaveTextContent('Installation');

    await user.click(within(row).getByRole('button', { name: 'SA-0045' }));
    const dialog = await screen.findByRole('dialog');
    await within(dialog).findByTestId('spare-part-act-line-1');
    expect(dialog).toHaveTextContent('SA-0045 · Move');
    expect(within(dialog).getByText('From printer').nextElementSibling).toHaveTextContent('Alpha');
  });

  it('does not name a printer outside the person’s printers a part was moved from', async () => {
    asUser(['spare_parts:read']);
    render(<ActModal actId={46} onClose={() => {}} />);
    const dialog = await screen.findByRole('dialog');
    await within(dialog).findByTestId('spare-part-act-line-1');
    expect(dialog).toHaveTextContent('SA-0046 · Move');
    expect(within(dialog).getByText('From printer').nextElementSibling).toHaveTextContent('A printer outside your printers');
  });
});
