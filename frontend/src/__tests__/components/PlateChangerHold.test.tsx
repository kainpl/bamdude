/**
 * The queue page says why a swap printer gets no work (upstream #3575): its plate changer is empty. The flag is the
 * server's (`PrinterQueue.plate_changer_empty`); the strip names it with the refill, under the printer card's right.
 */

import { describe, it, expect, beforeEach, vi } from 'vitest';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { server } from '../mocks/server';
import { PlateChangerHold, PlateChangerHolds } from '../../components/PlateChangerHold';
import type { Permission, PrinterQueue } from '../../api/client';

const auth = vi.hoisted(() => ({ granted: new Set<string>() }));

vi.mock('../../contexts/AuthContext', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../contexts/AuthContext')>();
  return {
    ...actual,
    useAuth: () => ({ ...actual.useAuth(), hasPermission: (p: Permission) => auth.granted.has(p) }),
  };
});

const queue = (id: number, empty: boolean | undefined): PrinterQueue => ({
  id,
  printer_id: id,
  printer_name: `A1M-${id}`,
  printer_model: 'A1 Mini',
  status: 'idle',
  is_paused: false,
  auto_distribute_eligible: true,
  last_activity_at: null,
  current_item_id: null,
  pending_count: 0,
  completed_count: 0,
  failed_count: 0,
  cancelled_count: 0,
  skipped_count: 0,
  total_count: 0,
  plate_changer_empty: empty,
  plate_capacity: empty ? 8 : null,
  created_at: '2026-12-01T00:00:00Z',
  updated_at: '2026-12-21T00:00:00Z',
});

const NOTE = /The plate changer is empty/;

describe('PlateChangerHold', () => {
  let refilled: number[];

  beforeEach(() => {
    refilled = [];
    auth.granted = new Set(['printers:clear_plate']);
    server.use(
      http.post('/api/v1/printers/:id/refill-plates', ({ params }) => {
        refilled.push(Number(params.id));
        return HttpResponse.json({ id: Number(params.id), plate_capacity: 8, plates_remaining: 8 });
      }),
    );
  });

  it.each([false, undefined])('draws nothing while the changer is not empty (%s)', (empty) => {
    render(<PlateChangerHold queue={queue(4, empty)} />);
    expect(screen.queryByText(NOTE)).not.toBeInTheDocument();
  });

  it('says why the queue gets nothing and refills only after the question', async () => {
    render(<PlateChangerHold queue={queue(4, true)} />);
    expect(screen.getByText(NOTE)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Refilled / Emptied' }));
    expect(refilled).toEqual([]);
    expect(await screen.findByText(/The count goes back to 8/)).toBeInTheDocument();
    const confirm = screen.getAllByRole('button', { name: 'Refilled / Emptied' }).at(-1)!;
    fireEvent.click(confirm);
    await waitFor(() => expect(refilled).toEqual([4]));
  });

  it('without the plate right, the refill is there but inert', () => {
    auth.granted = new Set();
    render(<PlateChangerHold queue={queue(4, true)} />);
    expect(screen.getByRole('button', { name: 'Refilled / Emptied' })).toBeDisabled();
  });
});

describe('PlateChangerHolds (the list view)', () => {
  beforeEach(() => {
    auth.granted = new Set(['printers:clear_plate']);
  });

  it('names only the printers whose changer is empty, each with its refill', () => {
    render(<PlateChangerHolds queues={[queue(1, true), queue(2, false), queue(3, true)]} />);
    const strip = screen.getByTestId('queue-plate-changer-holds');
    expect(strip).toHaveTextContent('A1M-1');
    expect(strip).toHaveTextContent('A1M-3');
    expect(strip).not.toHaveTextContent('A1M-2');
    expect(screen.getAllByRole('button', { name: 'Refilled / Emptied' })).toHaveLength(2);
  });

  it('draws nothing when no changer is empty', () => {
    render(<PlateChangerHolds queues={[queue(1, false)]} />);
    expect(screen.queryByTestId('queue-plate-changer-holds')).not.toBeInTheDocument();
  });
});
