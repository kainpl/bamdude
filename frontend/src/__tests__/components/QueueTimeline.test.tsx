import { beforeEach, describe, expect, it, vi } from 'vitest';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { fireEvent, render, screen, within } from '../utils';
import { server } from '../mocks/server';
import { QueueTimeline } from '../../components/QueueNew/QueueTimeline';
import type { AutoQueueItem, PrinterQueue, PrintQueueItem, QueueTimeline as TimelineData } from '../../api/client';

const at = (minutes: number) => new Date(Date.now() + minutes * 60_000).toISOString();

const queue = { id: 3, printer_id: 3, printer_name: 'P1S-1', printer_model: 'P1S' } as PrinterQueue;
const row = { id: 11, queue_id: 3, printer_id: 3, status: 'pending', archive_name: 'Bracket.3mf' } as PrintQueueItem;
const job = { id: 21, status: 'pending', position: 1, library_file_name: 'Hook.3mf' } as AutoQueueItem;

const served: TimelineData = {
  now: at(0),
  horizon_seconds: 24 * 3600,
  assumptions: ['plate_cleared_at_once', 'no_operator_hours', 'manual_start_pressed'],
  bars: [
    { printer_id: 3, start: at(0), print_start: at(0), finish: at(60), queue_item_id: 11, auto_item_id: null, running: false, exact: true },
    { printer_id: 3, start: at(60), print_start: at(60), finish: at(180), queue_item_id: null, auto_item_id: 21, running: false, exact: true },
  ],
  undrawn: [
    { state: 'unplaced', printer_id: null, queue_item_id: null, auto_item_id: 22 },
    { state: 'later', printer_id: 3, queue_item_id: 12, auto_item_id: null },
  ],
  too_large: false,
};

function Harness({ autoForecast = true, onToggle = () => {} }: { autoForecast?: boolean; onToggle?: () => void }) {
  return (
    <QueueTimeline queues={[queue]} items={[row]} autoItems={[job]} autoForecast={autoForecast}
      onToggleAutoForecast={onToggle} timeFormat="24h" onEditItem={() => {}} onCancelItem={() => {}} onCancelBatch={() => {}} />
  );
}

describe('the queue timeline draws the server forecast', () => {
  let asked: string[];

  beforeEach(() => {
    asked = [];
    localStorage.removeItem('queueTimelineRangeHours');
    server.use(
      http.get('/api/v1/queue/timeline', ({ request }) => {
        asked.push(new URL(request.url).search);
        return HttpResponse.json(served);
      }),
    );
  });

  it('draws the queue row and the AutoQueue forecast on the printer lane, and lists what it cannot draw', async () => {
    render(<Harness />);
    const lane = await screen.findByTestId('timeline-lane-3');
    expect(await within(lane).findByTestId('timeline-row-11')).toHaveAttribute('data-hint', expect.stringContaining('Bracket.3mf'));
    expect(within(lane).getByTestId('timeline-auto-21')).toHaveAttribute('data-hint', expect.stringContaining('Hook.3mf'));
    expect(screen.getByTestId('timeline-undrawn-unplaced')).toHaveTextContent('#22');
    expect(screen.getByTestId('timeline-undrawn-later')).toHaveTextContent('#12');
    expect(asked).toEqual(['?hours=24']);
  });

  it('with the switch off, leaves the AutoQueue out – its bars and its undrawn jobs', async () => {
    const user = userEvent.setup();
    let toggled = 0;
    render(<Harness autoForecast={false} onToggle={() => { toggled += 1; }} />);
    expect(await screen.findByTestId('timeline-row-11')).toBeInTheDocument();
    expect(screen.queryByTestId('timeline-auto-21')).not.toBeInTheDocument();
    expect(screen.queryByTestId('timeline-undrawn-unplaced')).not.toBeInTheDocument();
    await user.click(screen.getByTestId('timeline-auto-forecast'));
    expect(toggled).toBe(1);
  });

  it('marks a lane whose plate changer is empty and says why its empty lane waits', async () => {
    server.use(http.get('/api/v1/queue/timeline', () => HttpResponse.json({ ...served, bars: [], undrawn: [] })));
    render(
      <QueueTimeline queues={[{ ...queue, plate_changer_empty: true }]} items={[]} autoItems={[]} autoForecast
        onToggleAutoForecast={() => {}} timeFormat="24h" onEditItem={() => {}} onCancelItem={() => {}} onCancelBatch={() => {}} />,
    );
    const lane = await screen.findByTestId('timeline-lane-3');
    expect(within(lane).getByTestId('timeline-plate-changer-3')).toHaveTextContent('Plate changer empty');
    expect(await within(lane).findByText('Queue waits: plate changer empty')).toBeInTheDocument();
  });

  it('asks for the window it shows', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await screen.findByTestId('timeline-row-11');
    await user.click(screen.getByRole('button', { name: '3d' }));
    await screen.findByTestId('timeline-row-11');
    expect(asked).toContain('?hours=72');
  });

  it('zooms into two hours with a tick every quarter hour, and keeps the window for the next visit', async () => {
    // upstream #3796: a whole day of short prints is a row of slivers.
    const user = userEvent.setup();
    const { unmount } = render(<Harness />);
    await screen.findByTestId('timeline-row-11');
    await user.click(screen.getByRole('button', { name: '2h' }));
    await screen.findByTestId('timeline-row-11');
    expect(asked).toContain('?hours=2');
    // 2 h from a little before now, a tick every 15 min: eight or nine of them.
    const ticks = screen.getAllByTestId('timeline-tick');
    expect(ticks.length).toBeGreaterThanOrEqual(8);
    expect(ticks.length).toBeLessThanOrEqual(9);
    unmount();

    asked = [];
    render(<Harness />);
    await screen.findByTestId('timeline-row-11');
    expect(asked).toEqual(['?hours=2']);
  });
});

describe('the timeline menu of a batch copy', () => {
  it('cancels the lane’s copies of a batch, naming that lane’s queue and counting only its copies', async () => {
    // One AutoQueue batch spread over two printers: two copies on this lane, one on another.
    const copy = (id: number, queueId: number) =>
      ({ id, queue_id: queueId, printer_id: queueId, status: 'pending', archive_name: 'Bracket.3mf', batch_id: 'shared' }) as PrintQueueItem;
    server.use(http.get('/api/v1/queue/timeline', () => HttpResponse.json({
      ...served,
      bars: [{ printer_id: 3, start: at(0), print_start: at(0), finish: at(60), queue_item_id: 11, auto_item_id: null, running: false, exact: true }],
      undrawn: [],
    })));
    const cancelBatch = vi.fn();
    render(
      <QueueTimeline queues={[queue]} items={[copy(11, 3), copy(12, 3), copy(13, 4)]} autoItems={[]} autoForecast={false}
        onToggleAutoForecast={() => {}} timeFormat="24h" onEditItem={() => {}} onCancelItem={() => {}} onCancelBatch={cancelBatch} />,
    );
    fireEvent.contextMenu(await screen.findByTestId('timeline-row-11'));
    fireEvent.click(await screen.findByText('Cancel batch (2)'));
    expect(cancelBatch).toHaveBeenCalledWith('shared', 3);
  });
});
