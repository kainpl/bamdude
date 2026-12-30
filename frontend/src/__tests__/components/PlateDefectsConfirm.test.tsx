import { beforeEach, describe, expect, it } from 'vitest';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { render, screen, within } from '../utils';
import { server } from '../mocks/server';
import { PlateDefectsRow } from '../../components/PlateDefectsRow';
import { usePlateDefects } from '../../hooks/usePlateDefects';

function Harness({ compact = false }: { compact?: boolean }) {
  const defects = usePlateDefects(5, true);
  return <PlateDefectsRow defects={defects} compact={compact} />;
}

const waiting = {
  archive_id: 77,
  print_name: 'Bracket',
  status: 'completed',
  quantity: 3,
  defective_count: 0,
  gate_token: 'g1',
  parts: [
    { id: 1, name: 'Arm', name_key: 'arm', quantity: 2, defective: 0 },
    { id: 2, name: 'Base', name_key: 'base', quantity: 1, defective: 0 },
  ],
};

describe('the plate defects row records the result on its own', () => {
  let sent: { what: string; body?: unknown }[];

  beforeEach(() => {
    sent = [];
    server.use(
      http.get('/api/v1/printers/5/waiting-print', () => HttpResponse.json(waiting)),
      http.post('/api/v1/archives/77/outcome-checked', () => {
        sent.push({ what: 'checked' });
        return HttpResponse.json({ id: 77 });
      }),
      http.patch('/api/v1/archives/77', async ({ request }) => {
        sent.push({ what: 'defects', body: await request.json() });
        return HttpResponse.json({ id: 77 });
      }),
      http.post('/api/v1/printers/5/clear-plate', () => {
        sent.push({ what: 'clear-plate' });
        return HttpResponse.json({});
      }),
    );
  });

  it('with nothing typed, confirms «no defects» – the mark only, the plate untouched', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(await screen.findByRole('button', { name: 'No defects' }));
    expect(await screen.findByTestId('plate-defects-confirmed')).toHaveTextContent('Result recorded');
    expect(sent).toEqual([{ what: 'checked' }]);
  });

  it('with counts typed, writes them per part with their sum', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(await screen.findByTestId('plate-defects-toggle'));
    const fields = screen.getByTestId('plate-defects-fields');
    const [arm] = within(fields).getAllByRole('spinbutton');
    await user.clear(arm);
    await user.type(arm, '1');
    await user.click(screen.getByTestId('plate-defects-confirm'));
    expect(await screen.findByTestId('plate-defects-confirmed')).toBeInTheDocument();
    expect(sent).toEqual([
      { what: 'defects', body: { parts_defective: [{ id: 1, defective: 1 }, { id: 2, defective: 0 }], defective_count: 1 } },
    ]);
  });

  it('says how many of them are on a shelf already', async () => {
    server.use(http.patch('/api/v1/archives/77', () => HttpResponse.json({ id: 77, defects_already_used: 1 })));
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(await screen.findByTestId('plate-defects-toggle'));
    const [arm] = within(screen.getByTestId('plate-defects-fields')).getAllByRole('spinbutton');
    await user.clear(arm);
    await user.type(arm, '2');
    await user.click(screen.getByTestId('plate-defects-confirm'));
    expect(await screen.findByText(/^1 of these parts was already received or given to stock/)).toBeInTheDocument();
  });

  it('once recorded, offers no counters – a later change goes through the archive', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(await screen.findByRole('button', { name: 'No defects' }));
    expect(await screen.findByTestId('plate-defects-confirmed')).toBeInTheDocument();
    expect(screen.queryByTestId('plate-defects-toggle')).toBeNull();
    expect(screen.queryByTestId('plate-defects-fields')).toBeNull();
  });

  it('reads a result recorded before a reload, or elsewhere, from the print – not from its own memory', async () => {
    server.use(http.get('/api/v1/printers/5/waiting-print', () => HttpResponse.json({ ...waiting, outcome_unchecked: false })));
    render(<Harness />);
    expect(await screen.findByTestId('plate-defects-confirmed')).toHaveTextContent('Result recorded');
    expect(screen.queryByTestId('plate-defects-confirm')).toBeNull();
    expect(screen.queryByTestId('plate-defects-toggle')).toBeNull();
  });

  it('what it recorded belongs to that print: the next print on the plate is asked again', async () => {
    let current: typeof waiting = waiting;
    server.use(
      http.get('/api/v1/printers/5/waiting-print', () => HttpResponse.json(current)),
      http.post('/api/v1/archives/77/outcome-checked', () => {
        sent.push({ what: 'checked' });
        current = { ...waiting, archive_id: 78 };
        return HttpResponse.json({ id: 77 });
      }),
    );
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(await screen.findByRole('button', { name: 'No defects' }));
    expect(await screen.findByRole('button', { name: 'No defects' })).toBeInTheDocument();
    expect(screen.queryByTestId('plate-defects-confirmed')).toBeNull();
  });

  it('drawn compact in a list row, takes smaller type and fields – and the full name still on hover', async () => {
    const user = userEvent.setup();
    render(<Harness compact />);
    await user.click(await screen.findByTestId('plate-defects-toggle'));
    const fields = screen.getByTestId('plate-defects-fields');
    expect(within(fields).getByText('Arm')).toHaveClass('text-xs');
    expect(within(fields).getByText('Arm')).toHaveAttribute('data-hint', 'Arm');
    expect(within(fields).getAllByRole('spinbutton')[0]).toHaveClass('w-14', 'py-1');
  });
});
