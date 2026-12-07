import { useState } from 'react';
/**
 * A printer's «Retry all» / «Delete all» above the jobs below its queue (the old card's Problems block):
 * each reads every page of the queue's issue rows at the click, freezes what it read for its confirmation
 * and sends exactly those ids in one request. «Delete all» counts the failed and cancelled rows the user
 * may delete (never a skipped one); «Retry all» leaves a row its plate answer waits on to the printer.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { screen, waitFor, fireEvent, within } from '@testing-library/react';
import { delay, http, HttpResponse } from 'msw';
import { render } from '../utils';
import { server } from '../mocks/server';
import { QueueIssueActions } from '../../components/QueueNew/QueueIssueActions';
import { useQueueActions } from '../../components/QueueNew/useQueueActions';
import type { FailedEntry } from '../../components/QueueNew/model';
import { useAuth } from '../../contexts/AuthContext';
import { api, type PrinterQueue, type PrintQueueItem } from '../../api/client';

const queue: PrinterQueue = {
  id: 7,
  printer_id: 7,
  printer_name: 'A1-07',
  printer_model: 'A1',
  status: 'idle',
  is_paused: false,
  auto_distribute_eligible: true,
  last_activity_at: null,
  current_item_id: null,
  pending_count: 0,
  completed_count: 145,
  failed_count: 8,
  cancelled_count: 2,
  skipped_count: 1,
  total_count: 156,
  created_at: '2026-09-01T00:00:00Z',
  updated_at: '2026-09-22T00:00:00Z',
};

const row = (id: number, status: string, createdById: number | null = 1) => ({
  id,
  queue_id: 7,
  printer_id: 7,
  archive_id: id,
  position: id,
  status,
  archive_name: 'W49699__upd_plate_1',
  printer_name: 'A1-07',
  source_storage: 'ready',
  created_by_id: createdById,
});

const GATE = 'Jobs set to wait for a successful previous print will no longer be held back by these failures.';

/** The rows the page shows below the queue: what makes the commands appear at all. */
let shown: ReturnType<typeof row>[];

function Actions() {
  const actions = useQueueActions();
  const entries: FailedEntry[] = shown.map((item) => ({
    kind: 'failed', key: `f${item.id}`, lane: 7, item: item as unknown as PrintQueueItem, queue,
  }));
  return <QueueIssueActions queue={queue} entries={entries} actions={actions} />;
}

/** Renders the signed-in username, so a test can wait until the permissions it asserts on are loaded. */
function WhoAmI() {
  const { user } = useAuth();
  return <span>{user ? `user:${user.username}` : 'user:none'}</span>;
}

function renderActions() {
  return render(<><Actions /><WhoAmI /></>);
}

function signInAs(username: string, id: number, permissions: string[]) {
  server.use(
    http.get('/api/v1/auth/me', () =>
      HttpResponse.json({
        id, username, role: 'user', is_active: true, is_admin: false,
        groups: [{ id: 2, name: 'Operators' }], permissions, created_at: '2026-01-01T00:00:00Z',
      }),
    ),
  );
}

/** The farm's issue rows of queue 7, paged by id as `/queue/issues` pages them. */
function mockIssues(byStatus: Record<string, unknown[]>) {
  const issues = Object.values(byStatus).flat() as Array<{ id: number; status: string }>;
  shown = issues as ReturnType<typeof row>[];
  server.use(
    http.get('/api/v1/queue/issues', ({ request }) => {
      const params = new URL(request.url).searchParams;
      const cursor = Number(params.get('cursor') ?? 0);
      const limit = Number(params.get('limit') ?? 50);
      const selected = issues.filter(item => item.id > cursor).sort((a, b) => a.id - b.id);
      return HttpResponse.json({ items: selected.slice(0, limit), next_cursor: selected.length > limit ? selected[limit - 1].id : null });
    }),
  );
}

function answerBulkDelete(answer: (ids: number[]) => Response | { deleted_count: number; skipped_count: number }) {
  const posted: number[][] = [];
  server.use(
    http.post('/api/v1/queue/bulk-delete', async ({ request }) => {
      const body = (await request.json()) as { item_ids: number[] };
      posted.push(body.item_ids);
      const out = answer(body.item_ids);
      return out instanceof Response ? out : HttpResponse.json({ ...out, message: 'ok' });
    }),
  );
  return posted;
}

describe('a printer’s Delete all', () => {
  let posted: number[][];

  beforeEach(() => {
    mockIssues({
      failed: [row(1, 'failed'), row(2, 'failed')],
      cancelled: [row(3, 'cancelled')],
      skipped: [row(4, 'skipped')],
    });
    posted = answerBulkDelete((ids) => ({ deleted_count: ids.length, skipped_count: 0 }));
  });

  it('loads every page before freezing the ids', async () => {
    mockIssues({ failed: Array.from({ length: 101 }, (_, index) => row(index + 1, 'failed')) });
    renderActions();
    fireEvent.click(await screen.findByRole('button', { name: 'Delete all…' }));
    expect(await screen.findByRole('dialog')).toHaveTextContent('failed: 101, cancelled: 0?');
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }));
    await waitFor(() => expect(posted).toEqual([Array.from({ length: 101 }, (_, index) => index + 1)]));
  });

  it('cannot open the confirmation or write after a slow load is cancelled', async () => {
    server.use(http.get('/api/v1/queue/issues', async () => {
      await delay(150);
      return HttpResponse.json({ items: [row(1, 'failed')], next_cursor: null });
    }));
    renderActions();
    fireEvent.click(await screen.findByRole('button', { name: 'Delete all…' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel loading' }));
    await screen.findByRole('button', { name: 'Delete all…' });
    await delay(200);
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(posted).toEqual([]);
  });

  it('counts failed and cancelled but not skipped, asks, then sends exactly those ids', async () => {
    renderActions();
    fireEvent.click(await screen.findByRole('button', { name: 'Delete all…' }));
    // Counts stand after labels, never before a noun: two numbers in one sentence cannot both agree with it.
    const dialog = await screen.findByRole('dialog');
    expect(dialog).toHaveTextContent('Remove from the queue of A1-07 — failed: 2, cancelled: 1?');
    // Deleting failures is acknowledging them — the dialog says what that releases.
    expect(dialog).toHaveTextContent(GATE);
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }));
    await waitFor(() => expect(posted).toEqual([[1, 2, 3]]));
    expect(await screen.findByText('3 removed')).toBeInTheDocument();
  });

  it('does not mention the previous-success gate when only cancellations go', async () => {
    mockIssues({ cancelled: [row(3, 'cancelled')] });
    renderActions();
    fireEvent.click(await screen.findByRole('button', { name: 'Delete all…' }));
    const dialog = await screen.findByRole('dialog');
    expect(dialog).toHaveTextContent('failed: 0, cancelled: 1?');
    expect(dialog).not.toHaveTextContent(GATE);
  });

  it('counts only the rows this user may delete', async () => {
    // Operators read the whole farm but delete only their own; an external print's row has no creator.
    signInAs('op', 5, ['queue:read', 'queue:read_all', 'queue:delete_own']);
    mockIssues({ failed: [row(11, 'failed', 5), row(12, 'failed', 9)], cancelled: [row(13, 'cancelled', null)] });
    renderActions();
    await screen.findByText('user:op');
    fireEvent.click(await screen.findByRole('button', { name: 'Delete all…' }));
    expect(await screen.findByRole('dialog')).toHaveTextContent('failed: 1, cancelled: 0?');
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }));
    await waitFor(() => expect(posted).toEqual([[11]]));
  });

  it('confirms what it showed, even if the list moved while the dialog was open', async () => {
    renderActions();
    fireEvent.click(await screen.findByRole('button', { name: 'Delete all…' }));
    await screen.findByRole('dialog');
    mockIssues({ failed: [row(1, 'failed'), row(2, 'failed'), row(5, 'failed')], cancelled: [row(3, 'cancelled')] });
    expect(screen.getByRole('dialog')).toHaveTextContent('failed: 2, cancelled: 1?');
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }));
    await waitFor(() => expect(posted).toEqual([[1, 2, 3]]));
  });

  it('says how many were left in place', async () => {
    posted = answerBulkDelete(() => ({ deleted_count: 2, skipped_count: 1 }));
    renderActions();
    fireEvent.click(await screen.findByRole('button', { name: 'Delete all…' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Delete' }));
    expect(await screen.findByText('2 removed')).toBeInTheDocument();
    expect(await screen.findByText('1 left in place (changed or removed meanwhile)')).toBeInTheDocument();
  });

  it('says nothing was removed instead of «0 removed»', async () => {
    posted = answerBulkDelete(() => ({ deleted_count: 0, skipped_count: 3 }));
    renderActions();
    fireEvent.click(await screen.findByRole('button', { name: 'Delete all…' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Delete' }));
    expect(await screen.findByText('Nothing removed — the jobs changed or were removed meanwhile')).toBeInTheDocument();
    expect(screen.queryByText('0 removed')).toBeNull();
  });

  it('closes the dialog and shows the refusal when the request fails', async () => {
    posted = answerBulkDelete(() => HttpResponse.json({ detail: 'The queue is busy' }, { status: 500 }));
    renderActions();
    fireEvent.click(await screen.findByRole('button', { name: 'Delete all…' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Delete' }));
    expect(await screen.findByText('The queue is busy')).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  });

  it('is absent without a delete permission', async () => {
    signInAs('viewer', 2, ['queue:read']);
    renderActions();
    await screen.findByText('user:viewer');
    expect(screen.queryByRole('button', { name: /Delete all/ })).toBeNull();
  });

  it('stands only while a failed or cancelled job is below the queue', async () => {
    mockIssues({ skipped: [row(4, 'skipped')] });
    renderActions();
    await screen.findByText(/^user:/);
    expect(screen.queryByTestId('queue-issue-actions-7')).toBeNull();
  });
});

describe('a printer’s Retry all', () => {
  let requests: { queue_id: number; item_ids: number[] }[];
  beforeEach(() => {
    vi.restoreAllMocks();
    requests = [];
    mockIssues({ failed: [row(1, 'failed'), row(2, 'failed')], cancelled: [row(3, 'cancelled')] });
    server.use(http.post('/api/v1/queue/bulk-retry', async ({ request }) => {
      const body = await request.json() as { queue_id: number; item_ids: number[] };
      requests.push(body);
      return HttpResponse.json({ retried: body.item_ids, left_in_place: [], not_attempted: [] });
    }));
  });
  async function confirm() {
    fireEvent.click(await screen.findByRole('button', { name: 'Retry all…' }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Retry' }));
    return dialog;
  }

  it('names the execution archive when the retry is refused as a stale claim', async () => {
    server.use(http.post('/api/v1/queue/bulk-retry', () => HttpResponse.json({
      detail: { code: 'stale_execution_claim', params: { archive: 249 }, message: 'stale' },
    }, { status: 409 })));
    renderActions();
    await confirm();
    expect(await screen.findByText(/Check execution archive 249/)).toBeInTheDocument();
    expect(screen.queryByText(/Retry result could not be confirmed/)).not.toBeInTheDocument();
  });

  it('leaves the row a plate gate waits on to the printer, and says so before and after', async () => {
    mockIssues({ failed: [row(1, 'failed')], cancelled: [{ ...row(3, 'cancelled'), plate_answer_required: true }] });
    renderActions();
    fireEvent.click(await screen.findByRole('button', { name: 'Retry all…' }));
    const dialog = await screen.findByRole('dialog');
    expect(dialog).toHaveTextContent('failed: 1, cancelled: 0');
    expect(dialog).toHaveTextContent('Waiting for a plate answer on the printer card: 1.');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Retry' }));
    await waitFor(() => expect(requests).toHaveLength(1));
    expect(requests[0]).toEqual({ queue_id: 7, item_ids: [1] });
    expect(await screen.findByText(/1 returned to the queue Waiting for a plate answer on the printer card: 1\./)).toBeInTheDocument();
  });

  it('says why it has nothing to send when every row waits for its plate answer', async () => {
    mockIssues({ cancelled: [{ ...row(3, 'cancelled'), plate_answer_required: true }] });
    renderActions();
    fireEvent.click(await screen.findByRole('button', { name: 'Retry all…' }));
    expect(await screen.findByText(/every failed or cancelled job waits for a plate answer on the printer card \(1\)/)).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(requests).toEqual([]);
  });

  it('names a row the server left for its plate answer in the result', async () => {
    server.use(http.post('/api/v1/queue/bulk-retry', () => HttpResponse.json({
      retried: [1, 2], left_in_place: [{ id: 3, reason: 'plate_answer_required' }], not_attempted: [],
    })));
    renderActions();
    await confirm();
    expect(await screen.findByText(/Waiting for a plate answer on the printer card: 1/)).toBeInTheDocument();
  });

  it('retries cancelled-only issues and confirms each status count', async () => {
    mockIssues({ cancelled: [row(8, 'cancelled')], skipped: [row(9, 'skipped')] });
    renderActions();
    fireEvent.click(await screen.findByRole('button', { name: 'Retry all…' }));
    const dialog = await screen.findByRole('dialog');
    expect(dialog).toHaveTextContent('failed: 0, cancelled: 1');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Retry' }));
    await waitFor(() => expect(requests).toHaveLength(1));
    expect(requests[0]).toEqual({ queue_id: 7, item_ids: [8], cancelled_item_ids: [8] });
  });

  it('loads every page, then sends the one frozen block it confirmed', async () => {
    mockIssues({ failed: Array.from({ length: 101 }, (_, index) => row(index + 1, 'failed')), cancelled: [row(102, 'cancelled')] });
    renderActions();
    fireEvent.click(await screen.findByRole('button', { name: 'Retry all…' }));
    const dialog = await screen.findByRole('dialog');
    expect(dialog).toHaveTextContent('failed: 101, cancelled: 1');
    expect(dialog).toHaveTextContent('A1-07');
    expect(requests).toEqual([]);
    mockIssues({ failed: [row(999, 'failed')] });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Retry' }));
    expect(await screen.findByText('102 returned to the queue')).toBeInTheDocument();
    expect(requests).toEqual([{ queue_id: 7, item_ids: Array.from({ length: 102 }, (_, index) => index + 1), cancelled_item_ids: [102] }]);
  });

  it('reports every refusal category and what was not attempted', async () => {
    mockIssues({ failed: [row(1, 'failed'), row(2, 'failed'), row(5, 'failed'), row(6, 'failed')] });
    server.use(http.post('/api/v1/queue/bulk-retry', () => HttpResponse.json({
      retried: [1], left_in_place: [{ id: 2, reason: 'source_unavailable' }, { id: 5, reason: 'not_failed' }], not_attempted: [6],
    })));
    renderActions();
    await confirm();
    const toast = await screen.findByText(/Confirmed for 1 of 4 jobs/);
    expect(toast).toHaveTextContent('Saved source unavailable: 1');
    expect(toast).toHaveTextContent('Job state changed: 1');
    expect(toast).toHaveTextContent('Not attempted: 1');
  });

  it.each([403, 503])('does not replay an unconfirmed result (%s)', async (status) => {
    let calls = 0;
    server.use(http.post('/api/v1/queue/bulk-retry', () => {
      calls++;
      return HttpResponse.json({ detail: 'Retry unavailable' }, { status });
    }));
    renderActions();
    await confirm();
    expect(await screen.findByText(/Retry result could not be confirmed/)).toBeInTheDocument();
    expect(calls).toBe(1);
  });

  it('owns the whole operation past the section unmounting (a virtualized list scrolls it away)', async () => {
    mockIssues({ failed: [row(1, 'failed'), row(2, 'failed')] });
    let release = () => {};
    const barrier = new Promise<void>(resolve => { release = resolve; });
    server.use(http.post('/api/v1/queue/bulk-retry', async ({ request }) => {
      requests.push(await request.json() as { queue_id: number; item_ids: number[] });
      await barrier;
      return HttpResponse.json({ retried: [1, 2], left_in_place: [], not_attempted: [] });
    }));
    const retry = vi.spyOn(api, 'bulkRetryQueueItems');
    const single = vi.spyOn(api, 'retryQueueItem');
    function Toggle() {
      const [visible, setVisible] = useState(true);
      return <><button onClick={() => setVisible(value => !value)}>Toggle section</button>{visible && <Actions />}</>;
    }
    render(<Toggle />);
    const dialog = await confirm();
    await waitFor(() => expect(requests).toHaveLength(1));
    expect(screen.getByRole('button', { name: 'Delete all…' })).toBeDisabled();
    expect(within(dialog).getByRole('button', { name: 'Cancel' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'Toggle section' }));
    fireEvent.click(screen.getByRole('button', { name: 'Toggle section' }));
    expect(await screen.findByRole('button', { name: 'Retry all…' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'Toggle section' }));
    release();
    await retry.mock.results[0].value;
    expect(await screen.findByText('2 returned to the queue')).toBeInTheDocument();
    expect(requests[0].item_ids).toEqual([1, 2]);
    expect(single).not.toHaveBeenCalled();
  });

  it('is absent without the update permission', async () => {
    signInAs('viewer', 2, ['queue:read']);
    renderActions();
    await screen.findByText('user:viewer');
    expect(screen.queryByRole('button', { name: 'Retry all…' })).toBeNull();
  });

  it('can cancel the loading before any operation', async () => {
    server.use(http.get('/api/v1/queue/issues', async () => {
      await delay(150);
      return HttpResponse.json({ items: [row(1, 'failed')], next_cursor: null });
    }));
    renderActions();
    fireEvent.click(await screen.findByRole('button', { name: 'Retry all…' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel loading' }));
    await delay(200);
    expect(requests).toEqual([]);
    expect(screen.queryByRole('dialog')).toBeNull();
  });
});
