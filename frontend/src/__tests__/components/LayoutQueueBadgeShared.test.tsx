/** The sidebar reads compact counts; the order panel reads only its own order's queue (spec workshop-order-queue). */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { server } from '../mocks/server';
import { api } from '../../api/client';
import { farmPollJitterMs } from '../../api/farmReadBudget';
import { Layout } from '../../components/Layout';
import { OrderQueue } from '../../components/projects/OrderQueue';

describe('sidebar queue summary', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    server.use(
      http.get('/api/v1/printers/', () => HttpResponse.json([])),
      http.get('/api/v1/version', () => HttpResponse.json({ version: '0.0.0', build: 'test' })),
      http.get('/api/v1/settings/', () => HttpResponse.json({ check_updates: false })),
      http.get('/api/v1/external-links/', () => HttpResponse.json([])),
      http.get('/api/v1/smart-plugs/', () => HttpResponse.json([])),
      http.get('/api/v1/support/debug-logging', () => HttpResponse.json({ enabled: false })),
      http.get('/api/v1/auth/status', () => HttpResponse.json({ auth_enabled: false, requires_setup: false })),
      http.get('/api/v1/printers/developer-mode-warnings', () => HttpResponse.json([])),
      http.get('/api/v1/queue/summary', () => HttpResponse.json({ pending_count: 0, groups: [] })),
      http.get('/api/v1/auto-queue/summary', () => HttpResponse.json({ pending_count: 0 })),
      http.get('/api/v1/inbox/unread-count', () => HttpResponse.json({ unread_count: 0 })),
      http.get('/api/v1/queues/status-summary', () => HttpResponse.json({ queues: [], attention: 'none' })),
      http.get('/api/v1/maintenance/summary', () => HttpResponse.json({ total_due: 0, total_warning: 0, printers_with_issues: [] })),
    );
  });

  it('mounts no full farm-wide pending reader – the badge reads counts, the order panel its own order', async () => {
    // spec workshop-order-queue: the order panel used to be the one owner of
    // the farm-wide pending rows; it now reads only its order's queue.
    const getQueue = vi.spyOn(api, 'getQueue').mockResolvedValue([] as never);
    const getOrderQueue = vi
      .spyOn(api, 'getOrderQueue')
      .mockResolvedValue({ printing: [], pending: [], awaiting: [] } as never);
    vi.spyOn(api, 'getOrder').mockResolvedValue({ id: 1, name: 'O', status: 'active', lines: [] } as never);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });

    render(
      <QueryClientProvider client={client}>
        <Layout />
        <OrderQueue orderId={1} />
      </QueryClientProvider>,
    );

    await waitFor(() => expect(getOrderQueue).toHaveBeenCalledWith(1));
    await waitFor(() => expect(client.getQueryData(['queue', 'summary'])).toEqual({ pending_count: 0, groups: [] }));

    const pending = client
      .getQueryCache()
      .findAll({ queryKey: ['queue'] })
      .filter((q) => q.queryKey[q.queryKey.length - 1] === 'pending');
    expect(pending).toHaveLength(0);
    expect(getQueue.mock.calls.filter(([, status]) => status === 'pending')).toHaveLength(0);
    // The order panel keeps the queue lists' fallback cadence for its own query.
    const own = client.getQueryCache().find({ queryKey: ['project-queue', 1] })!;
    const interval = own.observers[0].options.refetchInterval;
    expect(typeof interval === 'function' ? interval(own) : interval).toBe(10_000 + farmPollJitterMs);
  });

  it('does not present a partial badge count as a complete zero after one summary fails', async () => {
    server.use(
      http.get('/api/v1/queue/summary', () => HttpResponse.json({ detail: 'unavailable' }, { status: 503 })),
      http.get('/api/v1/auto-queue/summary', () => HttpResponse.json({ pending_count: 3 })),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
    render(<QueryClientProvider client={client}><Layout /></QueryClientProvider>);
    await waitFor(() => expect(client.getQueryState(['queue', 'summary'])?.status).toBe('error'), { timeout: 3000 });
    const pill = await screen.findByTestId('nav-count-queue');
    expect(pill).toHaveTextContent('!');
    expect(pill).toHaveClass('bg-yellow-500/20');
    expect(pill).toHaveAttribute('data-hint', 'Queue count unavailable. Open the queue for details.');
  });

  it('counts waiting jobs in a green pill on the row and says what it counts', async () => {
    server.use(
      http.get('/api/v1/queue/summary', () => HttpResponse.json({ pending_count: 3, groups: [] })),
      http.get('/api/v1/auto-queue/summary', () => HttpResponse.json({ pending_count: 2, failed_count: 0 })),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
    render(<QueryClientProvider client={client}><Layout /></QueryClientProvider>);
    const pill = await screen.findByTestId('nav-count-queue', {}, { timeout: 3000 });
    await waitFor(() => expect(pill).toHaveTextContent('5'));
    expect(pill).toHaveClass('bg-bambu-green/20');
    expect(pill).toHaveAttribute('data-hint', 'Jobs waiting to print: 5 (printer queues – 3, AutoQueue – 2)');
    expect(pill.closest('[data-nav-icon]')).toBeNull();
    expect(pill.closest('a[href="/queue"]')).not.toBeNull();
  });

  it('shows the whole waiting count at the row’s right edge, the name giving way to it', async () => {
    server.use(http.get('/api/v1/queue/summary', () => HttpResponse.json({ pending_count: 12345, groups: [] })));
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
    render(<QueryClientProvider client={client}><Layout /></QueryClientProvider>);
    const pill = await screen.findByTestId('nav-count-queue', {}, { timeout: 3000 });
    await waitFor(() => expect(pill).toHaveTextContent(/^12345$/));
    expect(pill.previousElementSibling).toHaveClass('min-w-0', 'flex-1', 'truncate');
  });

  it('puts the queue’s state dot on its icon: yellow for a paused queue', async () => {
    server.use(http.get('/api/v1/queues/status-summary', () => HttpResponse.json({ queues: [], attention: 'paused' })));
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
    render(<QueryClientProvider client={client}><Layout /></QueryClientProvider>);
    const dot = await screen.findByTestId('nav-attention-queue', {}, { timeout: 3000 });
    expect(dot).toHaveClass('bg-yellow-500');
    expect(dot.closest('[data-nav-icon]')).not.toBeNull();
    expect(dot).toHaveAttribute('data-hint', 'A printer queue is paused');
  });

  it('a queue state that did not refresh is a yellow dot that says so', async () => {
    server.use(http.get('/api/v1/queues/status-summary', () => HttpResponse.json({}, { status: 503 })));
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
    render(<QueryClientProvider client={client}><Layout /></QueryClientProvider>);
    const dot = await screen.findByTestId('nav-attention-queue', {}, { timeout: 3000 });
    expect(dot).toHaveClass('bg-yellow-500');
    expect(dot).toHaveAttribute('data-hint', 'Queue states unavailable – the request failed');
  });

  it('on the icon rail the queue shows only its state dot – no count, not even its «!»', async () => {
    localStorage.setItem('sidebarExpanded', 'false');
    server.use(http.get('/api/v1/queues/status-summary', () => HttpResponse.json({ queues: [], attention: 'paused' })));
    // Whoever wants the number opens the panel: on the rail neither a count nor its failure shows.
    try {
      for (const summary of [
        () => HttpResponse.json({ pending_count: 4, groups: [] }),
        () => HttpResponse.json({}, { status: 503 }),
      ]) {
        let asked = 0;
        server.use(http.get('/api/v1/queue/summary', () => { asked += 1; return summary(); }));
        const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
        const view = render(<QueryClientProvider client={client}><Layout /></QueryClientProvider>);
        const dot = await screen.findByTestId('nav-attention-queue', {}, { timeout: 3000 });
        await waitFor(() => expect(asked).toBeGreaterThan(0));
        // The answer is in – a count, or a failure after the read's one retry – before the rail is looked at.
        await waitFor(() => {
          const state = client.getQueryState(['queue', 'summary']);
          expect(state?.fetchStatus).toBe('idle');
          expect(state?.status).not.toBe('pending');
        }, { timeout: 3000 });
        const link = dot.closest('a')!;
        expect(Array.from(link.querySelectorAll('[data-nav-mark]'))).toEqual([dot]);
        view.unmount();
      }
    } finally {
      localStorage.removeItem('sidebarExpanded');
    }
  });

  it('every mark in the sidebar explains itself in the app’s own hint', async () => {
    server.use(
      http.get('/api/v1/queue/summary', () => HttpResponse.json({ pending_count: 2, groups: [] })),
      http.get('/api/v1/auto-queue/summary', () => HttpResponse.json({ pending_count: 0, failed_count: 1 })),
      http.get('/api/v1/inbox/unread-count', () => HttpResponse.json({ unread_count: 3 })),
      http.get('/api/v1/external-links/', () => HttpResponse.json([{
        id: 1, name: 'Farm app', url: 'https://example.invalid', icon: 'link', open_in_new_tab: true,
        custom_icon: null, nav_group: 'external', sort_order: 0, created_at: '', updated_at: '', badge_count: 2,
      }])),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
    render(<QueryClientProvider client={client}><Layout /></QueryClientProvider>);
    await screen.findByTestId('nav-count-queue', {}, { timeout: 3000 });
    await screen.findByTestId('nav-attention-queue', {}, { timeout: 3000 });
    await screen.findByTestId('nav-count-notifications', {}, { timeout: 3000 });
    await screen.findByTestId('external-link-badge-1', {}, { timeout: 3000 });
    const marks = Array.from(document.querySelectorAll('[data-nav-mark]'));
    expect(marks.length).toBeGreaterThanOrEqual(4);
    for (const mark of marks) expect(mark.getAttribute('data-hint') ?? '').not.toBe('');
    expect(screen.getByTestId('nav-count-notifications')).toHaveAttribute('data-hint', 'Unread notifications: 3');
    expect(screen.getByTestId('external-link-badge-1')).toHaveAttribute('data-hint', 'Count reported by Farm app: 2');
  });

  it('marks stopped AutoQueue jobs with the queue red dot, outside the pending count', async () => {
    server.use(http.get('/api/v1/auto-queue/summary', () => HttpResponse.json({ pending_count: 0, failed_count: 20 })));
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
    render(<QueryClientProvider client={client}><Layout /></QueryClientProvider>);
    const dot = await waitFor(() => {
      const found = document.querySelector('[data-testid="nav-attention-queue"]');
      expect(found).not.toBeNull();
      return found!;
    }, { timeout: 3000 });
    expect(dot).toHaveClass('bg-red-500');
    expect(dot).toHaveAttribute('aria-label', 'AutoQueue jobs stopped until Retry: 20');
    expect(dot).toHaveAttribute('data-hint', 'AutoQueue jobs stopped until Retry: 20');
    expect(dot.closest('[data-nav-icon]')).not.toBeNull();
    // Not waiting work: the pending badge stays away.
    expect(document.querySelector('a[href="/queue"] .bg-yellow-500')).toBeNull();
  });

  it('marks a printer waiting for its plate with a yellow dot on the Printers icon, not at the row’s edge', async () => {
    server.use(
      http.get('/api/v1/queue/summary', () =>
        HttpResponse.json({ pending_count: 1, groups: [{ queue_id: 1, printer_id: 1, pending_count: 1 }] })),
      http.get('/api/v1/printers/1/status', () =>
        HttpResponse.json({ connected: true, state: 'FINISH', awaiting_plate_clear: true })),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
    render(<QueryClientProvider client={client}><Layout /></QueryClientProvider>);
    const dot = await waitFor(() => {
      const found = document.querySelector('a[href="/"] [data-testid="nav-attention-printers"]');
      expect(found).not.toBeNull();
      return found!;
    }, { timeout: 3000 });
    expect(dot).toHaveClass('bg-yellow-500', 'h-2.5', 'w-2.5', 'absolute');
    expect(dot).toHaveAttribute('aria-label', 'A printer is waiting for its plate to be cleared');
    // On the icon's corner, as the queue's and Maintenance's state dots.
    expect(dot.closest('[data-nav-icon]')).not.toBeNull();
    expect(dot).toHaveAttribute('data-hint', 'A printer is waiting for its plate to be cleared');
    expect(dot).not.toHaveTextContent(/./);
  });

  it('keeps the navigation name in a collapsed status-error tooltip', async () => {
    localStorage.setItem('sidebarExpanded', 'false');
    server.use(
      http.get('/api/v1/queues/status-summary', () => HttpResponse.json({}, { status: 503 })),
      http.get('/api/v1/maintenance/summary', () => HttpResponse.json({}, { status: 503 })),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
    render(<QueryClientProvider client={client}><Layout /></QueryClientProvider>);
    await waitFor(() => expect(document.querySelector('a[href="/queue"]')).toHaveAttribute('data-hint', 'Queue · Attention status unavailable'), { timeout: 3000 });
    await waitFor(() => expect(document.querySelector('a[href="/maintenance"]')).toHaveAttribute('data-hint', 'Maintenance · Attention status unavailable'), { timeout: 3000 });
    localStorage.removeItem('sidebarExpanded');
  });
});
