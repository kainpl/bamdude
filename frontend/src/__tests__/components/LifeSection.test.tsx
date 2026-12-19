/**
 * The maintenance page's «Service life» (spec equipment-wear §6): every printer, accessory and
 * part against its own life, as the server lists and orders them — soon at 10 % left, due at the
 * end, and «needs action» where a price waits on it for a life or a valuation.
 */
import { describe, expect, it, beforeEach } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';

import { render } from '../utils';
import { server } from '../mocks/server';
import { LifeSection } from '../../components/spare-parts/LifeSection';
import type { LifeRow } from '../../api/client';

const subjects: LifeRow[] = [
  { subject: { kind: 'printer', id: 1 }, label: 'Alpha', printer_id: 1, basis: 'hours', used: 4600, life: 5000,
    left: 400, level: 'soon', needs_action: false, pending_amount: null, pending_ids: [] },
  { subject: { kind: 'instance', id: 4 }, label: 'Nozzle Bambu 0.4 · SI-0004', printer_id: 1, basis: 'prints',
    used: 210, life: 200, left: 0, level: 'due', needs_action: false, pending_amount: null, pending_ids: [] },
  { subject: { kind: 'printer', id: 2 }, label: 'Beta', printer_id: 2, basis: 'hours', used: 10, life: null, left: null,
    level: 'ok', needs_action: true, pending_amount: 12, pending_ids: [31, 32] },
];

beforeEach(() => {
  server.use(http.get('/api/v1/spare-parts/life', () => HttpResponse.json({ items: [], total: 0, subjects })));
});

describe('LifeSection', () => {
  it('lists each subject against its own life, in the server’s order', async () => {
    render(<LifeSection />);

    const rows = await screen.findAllByTestId(/^life-row-/);
    expect(rows.map((row) => row.getAttribute('data-testid'))).toEqual([
      'life-row-printer-1',
      'life-row-instance-4',
      'life-row-printer-2',
    ]);
    expect(rows[0]).toHaveTextContent('4600 of 5000 h');
    expect(rows[0]).toHaveTextContent('400 h');
    expect(rows[0]).toHaveTextContent('Soon');
    expect(rows[1]).toHaveTextContent('210 of 200 prints');
    expect(rows[1]).toHaveTextContent('Life reached');
    expect(rows[2]).toHaveTextContent('no life set');
    expect(rows[2]).toHaveTextContent('Needs action');
    expect(rows[2]).toHaveTextContent('$12.00 waits');
  });

  it('opens a subject’s valuation from its row', async () => {
    server.use(
      http.get('/api/v1/printers/2/depreciation', () =>
        HttpResponse.json({ printer_id: 2, hours: 10, standing: null, valuations: [], pending_amount: 12 }),
      ),
    );
    const user = userEvent.setup();
    render(<LifeSection />);
    const row = await screen.findByTestId('life-row-printer-2');
    await user.click(within(row).getByRole('button', { name: 'Value Beta' }));

    expect(await screen.findByRole('dialog', { name: /Beta/ })).toBeInTheDocument();
  });

  it('lets the waiting prices go into the repair costs', async () => {
    const discarded: string[] = [];
    server.use(
      http.post('/api/v1/spare-parts/pending-prices/:id/discard', ({ params }) => {
        discarded.push(String(params.id));
        return HttpResponse.json({ ok: true });
      }),
    );
    const user = userEvent.setup();
    render(<LifeSection />);
    const row = await screen.findByTestId('life-row-printer-2');
    await user.click(within(row).getByRole('button', { name: 'Leave $12.00 in the repair costs' }));

    await waitFor(() => expect(discarded).toEqual(['31', '32']));
  });

  it('offers no action on a row nothing waits on', async () => {
    render(<LifeSection />);
    const row = await screen.findByTestId('life-row-printer-1');
    expect(within(row).queryByRole('button', { name: /repair costs/ })).toBeNull();
  });

  it('says when nothing counts a life', async () => {
    server.use(http.get('/api/v1/spare-parts/life', () => HttpResponse.json({ items: [], total: 0, subjects: [] })));
    render(<LifeSection />);

    expect(await screen.findByText('Nothing counts a life yet.')).toBeInTheDocument();
  });
});
