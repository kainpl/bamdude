import { beforeEach, describe, expect, it } from 'vitest';
import userEvent from '@testing-library/user-event';
import { screen, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { server } from '../mocks/server';
import { QueueNewPage } from '../../pages/QueueNewPage';

const queue = (id: number, name: string) => ({
  id, printer_id: id, printer_name: name, printer_model: 'X1C', printer_tags: [], status: 'idle', is_paused: false,
  auto_distribute_eligible: true, last_activity_at: null, current_item_id: null, pending_count: 0, completed_count: 0,
  failed_count: 0, cancelled_count: 0, skipped_count: 0, total_count: 0, created_at: '', updated_at: '',
});

const job = (id: number, queueId: number, position: number, name: string, batch: string | null = null) => ({
  id, queue_id: queueId, printer_id: queueId, archive_id: null, library_file_id: id, library_file_name: name, position,
  status: 'pending', print_time_seconds: 3600, filament_used_grams: 12, scheduled_time: null, manual_start: false,
  waiting_reason: null, batch_id: batch, origin: 'queue', created_at: '2026-12-06T00:00:00Z',
});

describe('QueueNewPage', () => {
  beforeEach(() => {
    // A view chosen in one test stays in the address (?view=) for the next one.
    window.history.replaceState(null, '', '/');
    // These read the real queues; the demo has its own test below.
    localStorage.setItem('queueNewPrefs', JSON.stringify({ demo: false }));
    server.use(
      http.get('/api/v1/queues/', () => HttpResponse.json([queue(1, 'Alpha'), queue(2, 'Beta')])),
      http.get('/api/v1/queue/', () => HttpResponse.json([
        job(100, 1, 1, 'bracket.3mf', 'b1'),
        job(101, 1, 2, 'bracket.3mf', 'b1'),
        job(200, 2, 1, 'hook.3mf'),
        { ...job(300, 2, 0, 'running.3mf'), status: 'printing' },
      ])),
      http.get('/api/v1/queue/summary', () => HttpResponse.json({ pending_count: 3, groups: [] })),
      http.get('/api/v1/auto-queue/', () => HttpResponse.json([{
        id: 900, position: 1, status: 'pending', batch_id: null, waiting_reason: null, target_model: 'P1S',
        library_file_id: 9, library_file_name: 'clip.3mf', archive_id: null, been_jumped: false, created_at: '',
      }])),
    );
  });

  it('lists printer work, a batch as one group, and the AutoQueue', async () => {
    render(<QueueNewPage />);
    expect(await screen.findByText('hook.3mf')).toBeInTheDocument();
    expect(screen.getByText('bracket — copies: 2')).toBeInTheDocument();
    expect(screen.getByText('clip.3mf')).toBeInTheDocument();
    expect(screen.getByText('Items: 4', { exact: false })).toBeInTheDocument();
    expect(screen.getByText('Printing: 1')).toBeInTheDocument();
  });

  it('puts running prints first, then the printer queues, then the AutoQueue', async () => {
    render(<QueueNewPage />);
    await screen.findByText('hook.3mf');
    const order = ['running.3mf', 'hook.3mf', 'clip.3mf'].map((name) => screen.getByText(name));
    for (let i = 1; i < order.length; i++) {
      expect(order[i - 1].compareDocumentPosition(order[i]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    }
  });

  it('shows a section per printer, the AutoQueue last', async () => {
    const user = userEvent.setup();
    render(<QueueNewPage />);
    await screen.findByText('hook.3mf');
    await user.click(screen.getByRole('tab', { name: /by printer/i }));
    expect(screen.getByText('Alpha')).toBeInTheDocument();
    expect(screen.getByText('Beta')).toBeInTheDocument();
    // The old cards' commands on every printer section, and the AutoQueue's own.
    expect(screen.getAllByTitle('Load from library').length).toBeGreaterThanOrEqual(3);
    expect(screen.getAllByTitle('Pause queue')).toHaveLength(2);
    const sections = [...document.querySelectorAll('section')];
    expect(sections.at(-1)?.id).toBe('auto-queue');
  });

  it('opens in the view this viewer last chose, keeping the other preferences', async () => {
    const user = userEvent.setup();
    const first = render(<QueueNewPage />);
    await screen.findByText('hook.3mf');
    await user.click(screen.getByRole('tab', { name: /by printer/i }));
    first.unmount();
    // Back to the page without ?view= (the sidebar's link).
    window.history.replaceState(null, '', '/');
    render(<QueueNewPage />);
    expect(await screen.findByRole('tab', { name: /by printer/i })).toHaveAttribute('aria-selected', 'true');
    expect(JSON.parse(localStorage.getItem('queueNewPrefs')!)).toEqual({ demo: false, view: 'printer', collapsed: [] });
  });

  it('folds a section to its header and keeps it folded on the next visit', async () => {
    const user = userEvent.setup();
    const first = render(<QueueNewPage />);
    await screen.findByText('hook.3mf');
    await user.click(screen.getByRole('tab', { name: /by printer/i }));
    const beta = screen.getByText('Beta').closest('section')!;
    await user.click(within(beta).getByRole('button', { name: 'Collapse' }));
    expect(screen.queryByText('hook.3mf')).not.toBeInTheDocument();
    // The other printer's work is still there.
    expect(screen.getByText('bracket — copies: 2')).toBeInTheDocument();
    first.unmount();
    render(<QueueNewPage />);
    const again = (await screen.findByText('Beta')).closest('section')!;
    expect(within(again).getByRole('button', { name: 'Expand' })).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByText('hook.3mf')).not.toBeInTheDocument();
    await user.click(within(again).getByRole('button', { name: 'Expand' }));
    expect(await screen.findByText('hook.3mf')).toBeInTheDocument();
  });

  it('expands a group into its copies, each tagged with the group', async () => {
    const user = userEvent.setup();
    render(<QueueNewPage />);
    await user.click(await screen.findByText('bracket — copies: 2'));
    // The group's title, then the same tag on each of its two copies.
    expect(screen.getAllByText('bracket — copies: 2')).toHaveLength(3);
  });

  it('demo: jobs come from the archive and their commands stay on the page', async () => {
    localStorage.setItem('queueNewPrefs', JSON.stringify({ demo: true }));
    const sent: string[] = [];
    server.use(
      http.get('/api/v1/archives/', () => HttpResponse.json({
        data: [
          { id: 7, print_name: 'Gear 32T', filename: 'gear.3mf', thumbnail_path: null, print_time_seconds: 5400, filament_used_grams: 30, filament_type: 'PLA', filament_color: '#ffffff', sliced_for_model: 'X1C', bed_type: 'Textured PEI Plate', plate_index: 1 },
          { id: 8, print_name: 'Bracket M6', filename: 'bracket.3mf', thumbnail_path: null, print_time_seconds: 2400, filament_used_grams: 14, filament_type: 'PETG', filament_color: '#000000', sliced_for_model: 'X1C', bed_type: 'Cool Plate', plate_index: 1 },
        ],
        meta: { page: 1, per_page: 80, total: 2, pages: 1 },
      })),
      http.post('/api/v1/queue/:id/cancel', ({ params }) => {
        sent.push(String(params.id));
        return HttpResponse.json({});
      }),
    );
    const user = userEvent.setup();
    render(<QueueNewPage />);
    expect(await screen.findByText('Demo data')).toBeInTheDocument();
    // The real rows are not read; the made-up ones carry the archive's names.
    expect(await screen.findAllByText(/Gear 32T|Bracket M6/)).not.toHaveLength(0);
    expect(screen.queryByText('hook.3mf')).not.toBeInTheDocument();
    // A running print carries the printer card's filament line, made up like the print.
    expect(screen.getAllByTestId('usage-projection').length).toBeGreaterThan(0);
    const before = screen.getAllByTitle('Cancel item').length;
    await user.click(screen.getAllByTitle('Cancel item')[0]);
    expect(screen.getAllByTitle('Cancel item')).toHaveLength(before - 1);
    expect(sent).toEqual([]);
  });

  it('demo: a finished printer asks for its plate in the list, and the answer stays on the page', async () => {
    const gear = { id: 7, print_name: 'Gear 32T', filename: 'gear.3mf', thumbnail_path: null, print_time_seconds: 5400, filament_used_grams: 30, filament_type: 'PLA', filament_color: '#ffffff', sliced_for_model: 'X1C', bed_type: 'Textured PEI Plate', plate_index: 1, extra_data: null };
    localStorage.setItem('queueNewPrefs', JSON.stringify({ demo: true, view: 'list' }));
    const sent: string[] = [];
    server.use(
      // The demo's third printer is the one that finished.
      http.get('/api/v1/queues/', () => HttpResponse.json([queue(1, 'Alpha'), queue(2, 'Beta'), queue(3, 'Gamma')])),
      // One archive, so the finished print borrows it — its facts and every mark the demo puts on it.
      http.get('/api/v1/archives/', () => HttpResponse.json({ data: [gear], meta: { page: 1, per_page: 80, total: 1, pages: 1 } })),
      http.get('/api/v1/archives/7', () => HttpResponse.json(gear)),
      http.get('/api/v1/printers/:id/waiting-print', () => {
        sent.push('waiting-print');
        return HttpResponse.json({});
      }),
      http.post('/api/v1/printers/:id/clear-plate', () => {
        sent.push('clear-plate');
        return HttpResponse.json({});
      }),
    );
    const user = userEvent.setup();
    render(<QueueNewPage />);
    // The made-up plate holds parts to grade; the row carries the archive's marks.
    await user.click(await screen.findByTestId('plate-defects-toggle'));
    expect(screen.getByTestId('plate-defects-fields')).toBeInTheDocument();
    expect(await screen.findByTestId('archive-outcome-unchecked')).toBeInTheDocument();
    expect(screen.getAllByText('SWAP').length).toBeGreaterThan(0);
    // The result is recorded on the page; the plate still asks for its answer.
    await user.click(screen.getByTestId('plate-defects-confirm'));
    expect(screen.getByTestId('plate-defects-confirmed')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /Clear plate/ }));
    expect(screen.getByText('Plate cleared - ready for next print')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Repeat print/ })).not.toBeInTheDocument();
    expect(sent).toEqual([]);
  });

  it('demo: failed jobs show their reason, and retry and remove stay on the page', async () => {
    localStorage.setItem('queueNewPrefs', JSON.stringify({ demo: true }));
    const sent: string[] = [];
    server.use(
      http.get('/api/v1/archives/', () => HttpResponse.json({ data: [], meta: { page: 1, per_page: 80, total: 0, pages: 1 } })),
      http.post('/api/v1/queue/:id/retry', ({ params }) => {
        sent.push(`retry ${params.id}`);
        return HttpResponse.json({});
      }),
      http.delete('/api/v1/queue/:id', ({ params }) => {
        sent.push(`delete ${params.id}`);
        return HttpResponse.json({});
      }),
    );
    const user = userEvent.setup();
    render(<QueueNewPage />);
    // Two printers: the first has one failure, the second two different ones.
    expect(await screen.findByText(/^Adhesion failure: /)).toBeInTheDocument();
    expect(screen.getByText(/^Clogged nozzle: /)).toBeInTheDocument();
    expect(screen.getByText(/^Dispatch: upload failed: /)).toBeInTheDocument();
    // «Remove from queue» belongs to a failed printer job only (the AutoQueue's failed job has its own retry).
    expect(screen.getAllByTitle('Remove from queue')).toHaveLength(3);
    // In the list they sit below every printer's queued work and above the AutoQueue.
    const follows = (a: Element, b: Element) => !!(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
    const firstFailed = screen.getAllByTitle('Remove from queue')[0];
    const lastFailed = screen.getAllByTitle('Remove from queue').at(-1)!;
    expect(follows(screen.getAllByTitle('Cancel item').at(-1)!, firstFailed)).toBe(true);
    expect(follows(lastFailed, screen.getAllByTitle('Assign now')[0])).toBe(true);
    await user.click(screen.getAllByTitle('Remove from queue')[0]);
    const failedRow = screen.getAllByTitle('Remove from queue')[0].parentElement!;
    await user.click(within(failedRow).getByTitle('Retry'));
    expect(screen.getAllByTitle('Remove from queue')).toHaveLength(1);
    expect(sent).toEqual([]);
  });
});
