import { describe, it, expect, vi } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { server } from '../mocks/server';
import { AddPrinterModal, EditPrinterModal } from '../../pages/PrintersPage';
import type { Printer } from '../../api/client';

// Its own load in the staggered-start groups: empty inherits the model's number and says which.
const LABEL = 'Staggered-start load';
const printer = {
  id: 78, name: 'Synthetic B', model: 'H2D', nozzle_count: 2, is_active: true, tags: [], tag_ids: [],
  serial_number: 'SYNTHETIC78', ip_address: '192.0.2.78', stagger_load: 7,
} as unknown as Printer;

function serve(settings: Record<string, unknown> = { stagger_model_loads: '{"H2D":4}', stagger_default_load: 2 }) {
  const patches: Record<string, unknown>[] = [];
  server.use(
    http.get('/api/v1/settings/', () => HttpResponse.json(settings)),
    http.get('/api/v1/macros/swap-profiles', () => HttpResponse.json([])),
    http.post('/api/v1/printers/diagnostic', () => HttpResponse.json({ checks: [] })),
    http.get('/api/v1/inventory/spools/auto-stock-groups', () => HttpResponse.json([])),
    http.patch('/api/v1/printers/78', async ({ request }) => {
      const body = (await request.json()) as Record<string, unknown>;
      patches.push(body);
      return HttpResponse.json({ ...printer, ...body });
    }),
  );
  return patches;
}

describe('the printer form’s staggered-start load', () => {
  it('shows the saved number and sends null when it is emptied', async () => {
    const patches = serve();
    render(<EditPrinterModal printer={printer} onClose={() => {}} />);
    const field = await screen.findByLabelText(LABEL);
    expect(field).toHaveValue(7);
    await userEvent.clear(field);
    await waitFor(() => expect(field).toHaveAttribute('placeholder', '4'));
    await userEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
    await waitFor(() => expect(patches).toHaveLength(1));
    expect(patches[0].stagger_load).toBeNull();
  });

  it('offers the default to a printer being added, whose model has no number', async () => {
    serve();
    render(<AddPrinterModal onClose={() => {}} onAdd={vi.fn()} existingSerials={[]} />);
    const field = await screen.findByLabelText(LABEL);
    expect(field).toHaveValue(null);
    await waitFor(() => expect(field).toHaveAttribute('placeholder', '2'));
  });
});
