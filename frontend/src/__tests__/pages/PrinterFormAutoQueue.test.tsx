import { describe, it, expect, vi } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useQuery } from '@tanstack/react-query';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { server } from '../mocks/server';
import { AddPrinterModal, EditPrinterModal } from '../../pages/PrintersPage';
import { api, type Printer } from '../../api/client';

// Whether AutoQueue may place jobs on the printer: sent with a new printer, written on the queue of an existing one.
const LABEL = 'Takes AutoQueue jobs';
const printer = {
  id: 78, name: 'Synthetic B', model: 'H2D', nozzle_count: 2, is_active: true, tags: [], tag_ids: [],
  serial_number: 'SYNTHETIC78', ip_address: '192.0.2.78',
} as unknown as Printer;

/** The page behind the form, reading the farm's printers. */
function Fleet() {
  useQuery({ queryKey: ['printers'], queryFn: () => api.getPrinters() });
  return null;
}

function serve(eligible = true) {
  const calls: { to: string; body: Record<string, unknown> }[] = [];
  const record = (to: string) => async ({ request }: { request: Request }) => {
    calls.push({ to, body: (await request.json()) as Record<string, unknown> });
    return HttpResponse.json({});
  };
  server.use(
    http.get('/api/v1/settings/', () => HttpResponse.json({})),
    http.get('/api/v1/macros/swap-profiles', () => HttpResponse.json([])),
    http.post('/api/v1/printers/diagnostic', () => HttpResponse.json({ checks: [] })),
    http.get('/api/v1/inventory/spools/auto-stock-groups', () => HttpResponse.json([])),
    http.get('/api/v1/queues/', () => HttpResponse.json([{ id: 78, printer_id: 78, auto_distribute_eligible: eligible }])),
    http.patch('/api/v1/queues/78', record('queue')),
    http.patch('/api/v1/printers/78', record('printer')),
  );
  return calls;
}

describe('the printer form’s AutoQueue checkbox', () => {
  it('sends a new printer with the answer, on by default', async () => {
    serve();
    const onAdd = vi.fn();
    render(<AddPrinterModal onClose={() => {}} onAdd={onAdd} existingSerials={[]} />);
    const box = await screen.findByLabelText(LABEL);
    expect(box).toBeChecked();
    await userEvent.click(box);
    const fields = document.querySelectorAll<HTMLInputElement>('form input[required]');
    for (const field of fields) await userEvent.type(field, field.pattern ? '192.0.2.9' : 'SYN00009');
    await userEvent.click(screen.getByRole('button', { name: 'Add Printer' }));
    await waitFor(() => expect(onAdd).toHaveBeenCalled());
    expect(onAdd.mock.calls[0][0].auto_distribute_eligible).toBe(false);
  });

  it('lets AutoQueue in only once the printer is saved', async () => {
    const calls = serve(false);
    render(<EditPrinterModal printer={printer} onClose={() => {}} />);
    await userEvent.click(await screen.findByLabelText(LABEL));
    await userEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
    await waitFor(() => expect(calls.map((call) => call.to)).toEqual(['printer', 'queue']));
    expect(calls[1].body).toEqual({ auto_distribute_eligible: true });
  });

  it('keeps AutoQueue out when the printer is refused, and the form stays open', async () => {
    const calls = serve(false);
    const onClose = vi.fn();
    server.use(http.patch('/api/v1/printers/78', () => HttpResponse.json({ detail: 'Printer is busy' }, { status: 409 })));
    render(<EditPrinterModal printer={printer} onClose={onClose} />);
    await userEvent.click(await screen.findByLabelText(LABEL));
    await userEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
    expect(await screen.findByText('Printer is busy')).toBeInTheDocument();
    expect(calls).toEqual([]);
    expect(onClose).not.toHaveBeenCalled();
  });

  it('reads the saved printer again even when the queue is refused after it', async () => {
    serve(false);
    const onClose = vi.fn();
    let reads = 0;
    server.use(
      http.get('/api/v1/printers/', () => { reads += 1; return HttpResponse.json([printer]); }),
      http.patch('/api/v1/queues/78', () => HttpResponse.json({ detail: 'Queue refused' }, { status: 403 })),
    );
    render(<><Fleet /><EditPrinterModal printer={printer} onClose={onClose} /></>);
    await waitFor(() => expect(reads).toBe(1));
    await userEvent.click(await screen.findByLabelText(LABEL));
    await userEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
    expect(await screen.findByText('Queue refused')).toBeInTheDocument();
    await waitFor(() => expect(reads).toBe(2));
    expect(onClose).not.toHaveBeenCalled();
  });

  it('takes the printer out of AutoQueue before it is saved', async () => {
    const calls = serve(true);
    render(<EditPrinterModal printer={printer} onClose={() => {}} />);
    await userEvent.click(await screen.findByLabelText(LABEL));
    await userEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
    await waitFor(() => expect(calls.map((call) => call.to)).toEqual(['queue', 'printer']));
    expect(calls[0].body).toEqual({ auto_distribute_eligible: false });
    expect(calls[1].body).not.toHaveProperty('auto_distribute_eligible');
  });

  it('shows the saved answer and leaves the queue alone when it was not changed', async () => {
    const calls = serve(false);
    render(<EditPrinterModal printer={printer} onClose={() => {}} />);
    expect(await screen.findByLabelText(LABEL)).not.toBeChecked();
    await userEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
    await waitFor(() => expect(calls.map((call) => call.to)).toEqual(['printer']));
  });
});
