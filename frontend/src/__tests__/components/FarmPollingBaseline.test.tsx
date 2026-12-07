import { StrictMode } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, waitFor } from '@testing-library/react';
import { QueryClientProvider, QueryObserver } from '@tanstack/react-query';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { server } from '../mocks/server';
import { createAppQueryClient } from '../../utils/appQueryClient';
import { api, type PrinterQueue } from '../../api/client';
import { PrinterQueueWidget } from '../../components/PrinterQueueWidget';
import { FarmQueueScope } from '../../hooks/FarmQueueScope';
import { usePendingQueueItems, usePrintingQueueItems } from '../../hooks/useQueueItems';
import { QueueNewPage } from '../../pages/QueueNewPage';

const queue = (id: number): PrinterQueue => ({
  id,
  printer_id: id,
  printer_name: `Farm ${id}`,
  printer_model: 'P1S',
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
  created_at: '2026-09-25T00:00:00Z',
  updated_at: '2026-09-25T00:00:00Z',
});

describe('farm queue read ownership', () => {
  afterEach(() => vi.restoreAllMocks());

  it('keeps the existing status timer reset when live cache updates arrive', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const client = createAppQueryClient();
    const read = vi.fn().mockResolvedValue({ state: 'RUNNING' });
    const observer = new QueryObserver(client, {
      queryKey: ['printerStatus', 1], queryFn: read, refetchInterval: 30_000,
    });
    const unsubscribe = observer.subscribe(() => {});
    try {
      await waitFor(() => expect(read).toHaveBeenCalledTimes(1));
      for (let tick = 0; tick < 4; tick += 1) {
        await act(async () => { await vi.advanceTimersByTimeAsync(10_000); });
        client.setQueryData(['printerStatus', 1], { state: 'RUNNING', progress: tick });
      }
      expect(read).toHaveBeenCalledTimes(1);
      await act(async () => { await vi.advanceTimersByTimeAsync(30_000); });
      await waitFor(() => expect(read).toHaveBeenCalledTimes(2));
    } finally {
      unsubscribe();
      client.clear();
      vi.useRealTimers();
    }
  });

  /** The Queue page over `count` printers, the farm's rows (not the demo). */
  function serveFarm(count: number) {
    const reads: Array<{ queueId: string | null; status: string | null }> = [];
    let issueReads = 0;
    server.use(
      http.get('/api/v1/queues/', () => HttpResponse.json(Array.from({ length: count }, (_, index) => queue(index + 1)))),
      http.get('/api/v1/queue/', ({ request }) => {
        const params = new URL(request.url).searchParams;
        reads.push({ queueId: params.get('queue_id'), status: params.get('status') });
        return HttpResponse.json([]);
      }),
      http.get('/api/v1/queue/summary', () => HttpResponse.json({ pending_count: 0, groups: [] })),
      http.get('/api/v1/queue/issues', () => { issueReads += 1; return HttpResponse.json({ items: [], next_cursor: null }); }),
      http.get('/api/v1/auto-queue/', () => HttpResponse.json([])),
    );
    localStorage.setItem('queueNewPrefs', JSON.stringify({ demo: false }));
    window.history.replaceState(null, '', '/queue');
    return { reads, issueReads: () => issueReads };
  }

  it.each([1, 50, 100])('reads the farm’s rows once for %i printers, never per printer', async (count) => {
    const { reads, issueReads } = serveFarm(count);
    vi.spyOn(api, 'getPrinterStatus').mockResolvedValue({ connected: true, state: 'IDLE' } as never);
    const client = createAppQueryClient();
    const view = render(<QueryClientProvider client={client}><QueueNewPage /></QueryClientProvider>);

    // Pending and printing travel as ONE farm read (G03 D9); what stands below the queues as another.
    await waitFor(() => expect(reads.map(({ status }) => status).sort()).toEqual(['failed,skipped,cancelled', 'pending,printing']));
    expect(reads.filter(({ queueId }) => queueId !== null)).toHaveLength(0);
    expect(issueReads()).toBe(0);

    view.unmount();
    client.clear();
  });

  it('keeps the shared reads under StrictMode and leaves no interval after unmount', async () => {
    const { reads } = serveFarm(50);
    vi.spyOn(api, 'getPrinterStatus').mockResolvedValue({ connected: true, state: 'IDLE' } as never);
    const client = createAppQueryClient();
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const view = render(<StrictMode><QueryClientProvider client={client}><QueueNewPage /></QueryClientProvider></StrictMode>);
    try {
      await waitFor(() => {
        expect(client.getQueryState(['queue', 'all', 'active'])?.status).toBe('success');
        expect(client.getQueryState(['queue', 'all', 'issues'])?.status).toBe('success');
      });
      // The development double mount neither repeats the shared reads nor falls back to per-printer ones.
      expect(reads.filter(({ status }) => status === 'pending,printing')).toHaveLength(1);
      expect(reads.filter(({ queueId }) => queueId !== null)).toHaveLength(0);
      expect(vi.getTimerCount()).toBeGreaterThan(0);
      view.unmount();
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      client.clear();
      vi.useRealTimers();
    }
  });

  it('splits the one active read into its waiting and its running rows', async () => {
    const reads: Array<string | null> = [];
    server.use(http.get('/api/v1/queue/', ({ request }) => {
      reads.push(new URL(request.url).searchParams.get('status'));
      return HttpResponse.json([
        { id: -3, queue_id: 3, status: 'printing', is_virtual: true },
        { id: 1, queue_id: 1, status: 'pending' },
        { id: 2, queue_id: 1, status: 'printing' },
        { id: 4, queue_id: 3, status: 'pending' },
      ]);
    }));
    const client = createAppQueryClient();
    const seen: { pending?: number[]; printing?: number[] } = {};
    function Fleet() {
      const { data: pending } = usePendingQueueItems();
      const { data: printing } = usePrintingQueueItems();
      seen.pending = pending?.map(row => row.id);
      seen.printing = printing?.map(row => row.id);
      return null;
    }
    const view = render(<QueryClientProvider client={client}><Fleet /></QueryClientProvider>);
    await waitFor(() => expect(seen.pending).toEqual([1, 4]));
    expect(seen.printing).toEqual([-3, 2]);
    expect(reads).toEqual(['pending,printing']);
    view.unmount();
    client.clear();
  });

  it('turns off scoped readers when a farm owner takes over', async () => {
    const reads: string[] = [];
    const queueIds: Array<string | null> = [];
    server.use(
      http.get('/api/v1/queue/', ({ request }) => {
        const params = new URL(request.url).searchParams;
        reads.push(params.get('status') ?? '');
        queueIds.push(params.get('queue_id'));
        return HttpResponse.json([]);
      }),
      http.get('/api/v1/queue/summary', () => HttpResponse.json({ pending_count: 0, groups: [] })),
    );
    vi.spyOn(api, 'getPrinterStatus').mockResolvedValue({ connected: true, state: 'IDLE' } as never);
    const client = createAppQueryClient();
    // A printer's queue widget reads its own rows until a fleet screen owns the farm's.
    const card = (farm: boolean) => <QueryClientProvider client={client}>
      <FarmQueueScope rows={farm ? { pending: [], printing: [] } : null}>
        <PrinterQueueWidget printerId={1} printerState="IDLE" />
      </FarmQueueScope>
    </QueryClientProvider>;
    const view = render(card(false));
    await waitFor(() => expect(reads).toEqual(expect.arrayContaining(['pending'])));
    expect(queueIds.every(id => id === '1')).toBe(true); // one widget does not request the farm-wide list
    const scopedReads = reads.length;
    view.rerender(card(true));
    await waitFor(() => expect(client.getQueryCache().find({ queryKey: ['queue', 1, 'pending'] })?.isActive()).toBe(false));
    expect(reads).toHaveLength(scopedReads);
    view.unmount();
    client.clear();
  });

  it('keeps a page of 50 printers at one shared item poll across ten quiet minutes', async () => {
    const farm = serveFarm(50);
    vi.spyOn(api, 'getPrinterStatus').mockResolvedValue({ connected: true, state: 'IDLE' } as never);
    const client = createAppQueryClient();
    // Only owner intervals are virtual; MSW and waitFor retain real timers.
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const view = render(<QueryClientProvider client={client}><QueueNewPage /></QueryClientProvider>);
    try {
      await waitFor(() => expect(farm.reads.filter(({ status }) => status === 'pending,printing')).toHaveLength(1));
      for (let tick = 1; tick <= 60; tick += 1) {
        await act(async () => { await vi.advanceTimersByTimeAsync(10_000); });
        await waitFor(() => {
          expect(client.getQueryState(['queue', 'all', 'active'])?.fetchStatus).toBe('idle');
        });
      }
      const activeReads = farm.reads.filter(({ status }) => status === 'pending,printing').length;
      // Periodic work starts after the initial read and never exceeds one per
      // ten seconds — the two views (pending, printing) share the one read.
      // A stable ≤1 s tab jitter reduces the exact count. Nothing reads per printer, nor pages the issues.
      expect(activeReads).toBeGreaterThanOrEqual(50);
      expect(activeReads).toBeLessThanOrEqual(61);
      expect(farm.reads.filter(({ queueId }) => queueId !== null)).toHaveLength(0);
      expect(farm.issueReads()).toBe(0);
    } finally {
      view.unmount();
      client.clear();
      vi.useRealTimers();
    }
  }, 30_000);
});
