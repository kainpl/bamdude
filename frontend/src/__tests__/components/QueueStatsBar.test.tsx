import { describe, expect, it } from 'vitest';
import { screen } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { server } from '../mocks/server';
import { QueueStatsBar } from '../../components/Queue/QueueStatsBar';
import type { PrinterQueue } from '../../api/client';

describe('QueueStatsBar forecast duration', () => {
  it.each([
    [3540, '59m'],
    [3570, '1h'],
    [3599, '1h'],
    [7199, '2h'],
    [5400, '1h 30m'],
  ])('normalizes rounded minutes for %i seconds as %s', async (seconds, expected) => {
    server.use(http.get('/api/v1/queue/forecast', () => HttpResponse.json({
      free_at: '2026-11-02T22:00:00Z', free_seconds: seconds, unknown_prints: 0,
    })));
    render(<QueueStatsBar queues={[]} unassignedCount={0} belowQueues={[]} autoFailedCount={0} />);
    expect(await screen.findByText(expected)).toBeInTheDocument();
  });
});

describe('QueueStatsBar stopped queues and jobs waiting for a person', () => {
  const queue = (id: number, extra: Partial<PrinterQueue>) => ({
    id, printer_id: id, status: 'idle', is_paused: false, pending_count: 0, failed_count: 0, cancelled_count: 0, skipped_count: 0, ...extra,
  }) as PrinterQueue;
  const tile = (label: string) => screen.getByText(label).parentElement!;

  it('counts the queues an error or a pause holds, and splits them', async () => {
    render(<QueueStatsBar unassignedCount={0} belowQueues={[]} autoFailedCount={0} queues={[
      queue(1, { status: 'error' }),
      // An error and a pause at once: counted once, as an error — the card's own badge says so.
      queue(2, { status: 'error', is_paused: true }),
      queue(3, { status: 'printing', is_paused: true }),
      queue(4, { status: 'paused' }),
      queue(5, { status: 'printing' }),
    ]} />);
    const stopped = tile('Stopped');
    expect(stopped).toHaveTextContent('4');
    expect(stopped).toHaveTextContent('error 2 · paused 2');
  });

  it('counts a printer whose plate changer is empty, once, after its own error or pause', async () => {
    render(<QueueStatsBar unassignedCount={0} belowQueues={[]} autoFailedCount={0} queues={[
      queue(1, { plate_changer_empty: true }),
      queue(2, { plate_changer_empty: true, status: 'error' }),
      queue(3, { plate_changer_empty: true, is_paused: true }),
      queue(4, {}),
    ]} />);
    const stopped = tile('Stopped');
    expect(stopped).toHaveTextContent('3');
    expect(stopped).toHaveTextContent('error 1 · paused 1 · no plates 1');
  });

  it('counts the jobs standing below the queues and the AutoQueue failures, by state', async () => {
    const rows = ['failed', 'failed', 'skipped', 'cancelled', 'cancelled', 'cancelled'].map((status) => ({ status }));
    render(<QueueStatsBar unassignedCount={0} autoFailedCount={1} belowQueues={rows} queues={[
      queue(1, { skipped_count: 1 }),
      queue(2, {}),
    ]} />);
    const attention = tile('Need attention');
    expect(attention).toHaveTextContent('7');
    expect(attention).toHaveTextContent('failed 3 · cancelled 3 · skipped 1');
  });

  it('never counts the queue’s print history: its failed and cancelled counters are archives, not rows', async () => {
    render(<QueueStatsBar unassignedCount={0} autoFailedCount={0} belowQueues={[]} queues={[
      queue(1, { failed_count: 49, cancelled_count: 33 }),
    ]} />);
    expect(tile('Need attention').textContent).toBe('Need attention0');
  });

  it('says nothing is known until the rows below the queues and the AutoQueue are read', async () => {
    render(<QueueStatsBar unassignedCount={0} autoFailedCount={2} belowQueues={undefined} queues={[queue(1, {})]} />);
    expect(tile('Need attention').textContent).toBe('Need attention–');
  });

  it('says what each tile counts on hovering its icon', async () => {
    render(<QueueStatsBar unassignedCount={0} belowQueues={[]} autoFailedCount={0} queues={[]} />);
    for (const key of ['printing', 'pending', 'unassigned', 'remaining', 'stopped', 'attention']) {
      expect(screen.getByTestId(`stats-about-${key}`).getAttribute('data-hint')).toBeTruthy();
    }
    expect(screen.getByTestId('stats-about-stopped')).toHaveAttribute('data-hint', expect.stringContaining('until someone presses Resume'));
  });

  it('reads zero with no split when nothing is stopped or waiting', async () => {
    render(<QueueStatsBar unassignedCount={0} belowQueues={[]} autoFailedCount={0} queues={[queue(1, {})]} />);
    expect(tile('Stopped').textContent).toBe('Stopped0');
    expect(tile('Need attention').textContent).toBe('Need attention0');
  });
});
