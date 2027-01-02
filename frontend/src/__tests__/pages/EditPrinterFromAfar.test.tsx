import { afterEach, expect, it } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { server } from '../mocks/server';
import { EditPrinterModal } from '../../pages/PrintersPage';
import type { Printer } from '../../api/client';
import { setFromAfar } from '../../utils/fromAfar';

const printer = {
  id: 78, name: 'Synthetic B', model: 'P1S', nozzle_count: 1, is_active: true, tags: [], tag_ids: [],
  serial_number: 'SYNTHETIC78', ip_address: '192.0.2.78', dispatch_priority: null,
} as unknown as Printer;

afterEach(() => setFromAfar(false));

it('from afar a printer keeps its address, and everything else is saved', async () => {
  const patches: Record<string, unknown>[] = [];
  server.use(
    http.get('/api/v1/macros/swap-profiles', () => HttpResponse.json([])),
    // The farm does not try a printer's connection for a visitor from afar.
    http.post('/api/v1/printers/diagnostic', () => HttpResponse.json({ detail: 'no' }, { status: 403 })),
    http.get('/api/v1/inventory/spools/auto-stock-groups', () => HttpResponse.json([])),
    http.patch('/api/v1/printers/78', async ({ request }) => {
      patches.push((await request.json()) as Record<string, unknown>);
      return HttpResponse.json(printer);
    }),
  );
  setFromAfar(true);
  render(<EditPrinterModal printer={printer} onClose={() => {}} />);
  expect(screen.getByDisplayValue('192.0.2.78')).toBeDisabled();
  expect(screen.getByText("A printer's address is changed at home only.")).toBeInTheDocument();
  await userEvent.type(screen.getByDisplayValue('Synthetic B'), '2');
  await userEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
  await waitFor(() => expect(patches).toHaveLength(1));
  expect(patches[0]).toMatchObject({ name: 'Synthetic B2', ip_address: '192.0.2.78' });
});

it('at home it can be changed', () => {
  render(<EditPrinterModal printer={printer} onClose={() => {}} />);
  expect(screen.getByDisplayValue('192.0.2.78')).toBeEnabled();
  expect(screen.queryByText("A printer's address is changed at home only.")).toBeNull();
});
