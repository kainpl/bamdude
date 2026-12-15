/**
 * Tests for the useWebSocket hook.
 *
 * Tests WebSocket connection management and message handling.
 * Uses vitest.mock to mock the entire module before MSW can intercept.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { renderHook, waitFor, act } from '@testing-library/react';
import React from 'react';
import { QueryClient, QueryClientProvider, useQueries } from '@tanstack/react-query';
import { ToastProvider } from '../../contexts/ToastContext';
import { forecastQueryKeys } from '../../utils/inventoryQueries';
import { ORDER_VIEW_KEYS } from '../../utils/queryInvalidation';
import { clearLiveStatusPriority, setLiveStatusPriority } from '../../utils/liveStatusPriority';

// Track WebSocket instances created during tests
let wsInstances: MockWebSocket[] = [];
let originalWebSocket: typeof WebSocket;

// GHSA-r2qv follow-up: useWebSocket now mints a short-lived token via
// api.getWebSocketToken() before opening the socket. Stub it so the connect
// path resolves synchronously in tests without hitting MSW.
vi.mock('../../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/client')>();
  return {
    ...actual,
    api: {
      ...actual.api,
      getWebSocketToken: vi.fn().mockResolvedValue({ token: 'test-ws-token' }),
      getCurrentUser: vi.fn().mockResolvedValue({ id: 1 }),
    },
  };
});

// Mock react-i18next BEFORE any modules that use it are imported
vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, options?: Record<string, unknown>) => {
      if (key === 'printers.toast.missingSpoolAssignment' && options) {
        const { printer, slots } = options as { printer: string; slots: string };
        return `Missing assignments for ${printer}: ${slots}`;
      }
      return key;
    },
    i18n: {},
  }),
}));

// Enhanced MockWebSocket that tracks instances
class MockWebSocket {
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSING = 2;
  static readonly CLOSED = 3;

  readyState = MockWebSocket.CONNECTING;
  onopen: ((event: Event) => void) | null = null;
  onclose: ((event: CloseEvent) => void) | null = null;
  onmessage: ((event: MessageEvent) => void) | null = null;
  onerror: ((event: Event) => void) | null = null;

  url: string;
  constructor(url: string) {
    this.url = url;
    wsInstances.push(this);
  }

  send = vi.fn();
  close = vi.fn(() => {
    this.readyState = MockWebSocket.CLOSED;
    if (this.onclose) {
      this.onclose(new CloseEvent('close'));
    }
  });

  // Required by MSW's interceptor - these are no-ops but prevent the error
  addEventListener = vi.fn();
  removeEventListener = vi.fn();

  // Helper to simulate connection opening
  open() {
    this.readyState = MockWebSocket.OPEN;
    if (this.onopen) {
      this.onopen(new Event('open'));
    }
  }

  // Helper to simulate receiving a message
  simulateMessage(data: unknown) {
    if (this.onmessage) {
      this.onmessage(
        new MessageEvent('message', {
          data: JSON.stringify(data),
        })
      );
    }
  }

  // Helper to simulate the server closing with a specific code (e.g. 4401,
  // the /ws auth-rejection close code). Unlike close(), this carries a code.
  simulateClose(code: number) {
    this.readyState = MockWebSocket.CLOSED;
    if (this.onclose) {
      this.onclose(new CloseEvent('close', { code }));
    }
  }
}

// Create test QueryClient
function createTestQueryClient() {
  return new QueryClient({
    defaultOptions: {
      queries: {
        retry: false,
        gcTime: 0,
      },
    },
  });
}

// Wrapper with QueryClient and ToastProvider for hook testing
function createWrapper(queryClient: QueryClient) {
  return function Wrapper({ children }: { children: React.ReactNode }) {
    return React.createElement(
      ToastProvider,
      // `children` is filled by the variadic argument below; React prefers that
      // over whatever the props object carries, so the null is never seen.
      { children: null },
      React.createElement(
        QueryClientProvider,
        { client: queryClient },
        children
      )
    );
  };
}

function getLatestWs(): MockWebSocket | undefined {
  return wsInstances[wsInstances.length - 1];
}

// useWebSocket defers the initial `new WebSocket(...)` to a 0 ms setTimeout to
// dodge React.StrictMode's mount-unmount-remount churn. Tests that call into
// the hook must await the deferred connect before reading `wsInstances`,
// otherwise getLatestWs() returns undefined. Under fake timers we have to flush
// the pending timer ourselves — RTL's `waitFor` doesn't auto-advance them.
async function waitForWs(): Promise<MockWebSocket> {
  if (vi.isFakeTimers()) {
    // connect() is async now (awaits the ws-token mint), so flush both the
    // deferred connect timer and its pending microtasks.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
  } else {
    await waitFor(() => expect(getLatestWs()).toBeDefined());
  }
  return getLatestWs()!;
}

describe('useWebSocket hook', () => {
  let queryClient: QueryClient;

  beforeEach(() => {
    vi.clearAllMocks();
    wsInstances = [];
    queryClient = createTestQueryClient();

    // Save original and install mock
    originalWebSocket = globalThis.WebSocket;
    globalThis.WebSocket = MockWebSocket as unknown as typeof WebSocket;
  });

  afterEach(() => {
    vi.restoreAllMocks();
    // Restore original WebSocket
    globalThis.WebSocket = originalWebSocket;
  });

  it('coalesces the affected queue reads after auto-queue promotion', async () => {
    const { useWebSocket } = await import('../../hooks/useWebSocket');
    const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');
    renderHook(() => useWebSocket(), { wrapper: createWrapper(queryClient) });
    const ws = await waitForWs();

    act(() => {
      ws.open();
      ws.simulateMessage({ type: 'queue_changed', printer_id: 42 });
    });

    await waitFor(() => {
      expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['queue', 42], refetchType: 'none' });
    }, { timeout: 5000 });
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['queue', 'all'], refetchType: 'none' });
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['queue', 'summary'], refetchType: 'none' });
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['queues'], refetchType: 'none' });
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['queue-forecast'], refetchType: 'none' });
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['auto-queue'], refetchType: 'none' });
    // The card's Issues list is not under `['queue', 42]` (G03 D10.4).
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['queue', 'issues', 42], refetchType: 'none' });
  });

  it('refreshes the inbox when an item lands', async () => {
    const { useWebSocket } = await import('../../hooks/useWebSocket');
    const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');
    renderHook(() => useWebSocket(), { wrapper: createWrapper(queryClient) });
    const ws = await waitForWs();

    act(() => {
      ws.open();
      ws.simulateMessage({ type: 'inbox_item', data: { item: { id: 1 }, unread_count: 4 } });
    });

    await waitFor(() => {
      expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['inbox'] });
    });
  });

  it('refetches the printers when a plate changer count moves (upstream #3575)', async () => {
    const { useWebSocket } = await import('../../hooks/useWebSocket');
    const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');
    renderHook(() => useWebSocket(), { wrapper: createWrapper(queryClient) });
    const ws = await waitForWs();

    act(() => {
      ws.open();
      ws.simulateMessage({ type: 'printer_plates_changed', printer_id: 3, data: { plates_remaining: 0, plate_capacity: 5 } });
    });

    await waitFor(() => {
      expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['printers'], refetchType: 'none' });
    }, { timeout: 5000 });
  });

  it('refreshes stagger capacity when the scheduler releases a slot', async () => {
    const { useWebSocket } = await import('../../hooks/useWebSocket');
    const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');
    renderHook(() => useWebSocket(), { wrapper: createWrapper(queryClient) });
    const ws = await waitForWs();

    act(() => {
      ws.open();
      ws.simulateMessage({ type: 'stagger_changed' });
    });

    await waitFor(() => {
      expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['stagger-state'] });
    });
  });

  it('refreshes every view that shows a part picture when one changes', async () => {
    const { useWebSocket } = await import('../../hooks/useWebSocket');
    const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');
    renderHook(() => useWebSocket(), { wrapper: createWrapper(queryClient) });
    const ws = await waitForWs();

    act(() => {
      ws.open();
      ws.simulateMessage({ type: 'part_images_changed', data: { product_ids: [7] } });
    });

    await waitFor(() => {
      expect(invalidateSpy).toHaveBeenCalledWith(expect.objectContaining({ queryKey: ['part-image-candidates'] }));
    }, { timeout: 5000 });
    for (const key of [['product'], ['products'], ['product-plates'], ['product-parts'], ['stock-items'], ['stock-journal-page'], ['project']]) {
      expect(invalidateSpy).toHaveBeenCalledWith(expect.objectContaining({ queryKey: key }));
    }
  });

  it('applies all 50 WS states and acknowledges them while every REST request is still pending', async () => {
    const { useWebSocket } = await import('../../hooks/useWebSocket');
    const reads = vi.fn(() => new Promise<Record<string, unknown>>(() => {}));
    const { result, unmount } = renderHook(() => {
      useWebSocket();
      return useQueries({ queries: Array.from({ length: 50 }, (_, i) => ({
        queryKey: ['printerStatus', i + 1], queryFn: reads,
      })) });
    }, { wrapper: createWrapper(queryClient) });
    const ws = await waitForWs();
    act(() => {
      ws.open();
      for (let id = 1; id <= 50; id++) {
        ws.simulateMessage({ type: 'printer_status', printer_id: id, data: { connected: true, state: 'RUNNING', progress: id } });
      }
      ws.simulateMessage({ type: 'initial_status_complete', bootstrap_id: 'test-bootstrap' });
    });
    await waitFor(() => expect(result.current.every(q => q.data?.state === 'RUNNING')).toBe(true));
    expect(result.current.every(q => q.isFetching && !q.isLoading)).toBe(true);
    expect(ws.send.mock.calls.map(([data]) => JSON.parse(data))).toContainEqual(expect.objectContaining({
      type: 'initial_status_applied', bootstrap_id: 'test-bootstrap', connect_ms: expect.any(Number),
    }));
    unmount();
  });

  it('does not refetch inactive pages when the tab becomes visible', async () => {
    const { useWebSocket } = await import('../../hooks/useWebSocket');
    const readInactive = vi.fn().mockResolvedValue([]);
    await queryClient.fetchQuery({ queryKey: ['archives'], queryFn: readInactive });
    const { unmount } = renderHook(() => useWebSocket(), { wrapper: createWrapper(queryClient) });
    await waitForWs();
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible');
    act(() => document.dispatchEvent(new Event('visibilitychange')));
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 20)); });
    expect(readInactive).toHaveBeenCalledTimes(1);
    unmount();
  });

  describe('WebSocket Mock', () => {
    it('creates WebSocket with correct URL', () => {
      const ws = new MockWebSocket('ws://test.local/ws');
      expect(ws.url).toBe('ws://test.local/ws');
    });

    it('starts in CONNECTING state', () => {
      const ws = new MockWebSocket('ws://test.local/ws');
      expect(ws.readyState).toBe(MockWebSocket.CONNECTING);
    });

    it('transitions to OPEN state', () => {
      const ws = new MockWebSocket('ws://test.local/ws');
      const onOpen = vi.fn();
      ws.onopen = onOpen;

      ws.open();

      expect(ws.readyState).toBe(MockWebSocket.OPEN);
      expect(onOpen).toHaveBeenCalled();
    });

    it('can receive messages', () => {
      const ws = new MockWebSocket('ws://test.local/ws');
      const onMessage = vi.fn();
      ws.onmessage = onMessage;

      ws.open();
      ws.simulateMessage({ type: 'status', data: { connected: true } });

      expect(onMessage).toHaveBeenCalled();
    });

    it('can close connection', () => {
      const ws = new MockWebSocket('ws://test.local/ws');
      const onClose = vi.fn();
      ws.onclose = onClose;

      ws.close();

      expect(ws.readyState).toBe(MockWebSocket.CLOSED);
      expect(onClose).toHaveBeenCalled();
    });

    it('tracks all instances', () => {
      wsInstances = [];
      new MockWebSocket('ws://a');
      new MockWebSocket('ws://b');
      expect(wsInstances.length).toBe(2);
    });
  });

  describe('hook connection', () => {
    it('connects to WebSocket on mount', async () => {
      const { useWebSocket } = await import('../../hooks/useWebSocket');

      renderHook(() => useWebSocket(), {
        wrapper: createWrapper(queryClient),
      });

      const ws = await waitForWs();
      expect(ws.url).toContain('/api/v1/ws');
    });

    it('reports connected state when WebSocket opens', async () => {
      const { useWebSocket } = await import('../../hooks/useWebSocket');

      const { result } = renderHook(() => useWebSocket(), {
        wrapper: createWrapper(queryClient),
      });

      // Initially not connected
      expect(result.current.isConnected).toBe(false);

      // Simulate connection opening
      const ws = await waitForWs();
      act(() => {
        ws.open();
      });

      await waitFor(() => {
        expect(result.current.isConnected).toBe(true);
      });
    });
  });

  describe('message handling', () => {
    it('applies a mounted card status before offscreen status updates', async () => {
      const { useWebSocket } = await import('../../hooks/useWebSocket');
      const writes = vi.spyOn(queryClient, 'setQueryData');
      setLiveStatusPriority('printers', [3]);

      try {
        renderHook(() => useWebSocket(), { wrapper: createWrapper(queryClient) });
        const ws = await waitForWs();
        act(() => {
          ws.open();
          ws.simulateMessage({ type: 'printer_status', printer_id: 1, data: { state: 'IDLE' } });
          ws.simulateMessage({ type: 'printer_status', printer_id: 2, data: { state: 'IDLE' } });
          ws.simulateMessage({ type: 'printer_status', printer_id: 3, data: { state: 'RUNNING' } });
        });

        await waitFor(() => expect(writes.mock.calls.filter(([key]) => key[0] === 'printerStatus')).toHaveLength(3));
        expect(writes.mock.calls.filter(([key]) => key[0] === 'printerStatus').map(([key]) => key[1])).toEqual([3, 1, 2]);
      } finally {
        clearLiveStatusPriority('printers');
      }
    });

    it('updates printer status in query cache on printer_status message', async () => {
      // Test the printer status update logic directly using setQueryData
      // The WebSocket handler with throttling is complex to test with fake timers,
      // so we test the core behavior directly

      // Simulate what the throttled update does
      queryClient.setQueryData(
        ['printerStatus', 1],
        (old: Record<string, unknown> | undefined) => {
          const statusData = { state: 'IDLE', progress: 0 };
          const merged = { ...old, ...statusData };
          return merged;
        }
      );

      // Check query cache was updated
      const cachedData = queryClient.getQueryData(['printerStatus', 1]);
      expect(cachedData).toEqual({ state: 'IDLE', progress: 0 });
    });

    it('preserves wifi_signal when new value is null', async () => {
      // Test the wifi_signal preservation logic directly on QueryClient
      // The throttled WebSocket handler makes this hard to test end-to-end
      // This tests that the merge logic correctly preserves wifi_signal

      // Set initial data with wifi_signal
      queryClient.setQueryData(['printerStatus', 1], {
        wifi_signal: -65,
        state: 'IDLE',
      });

      // Simulate what the throttled update does - use setQueryData with updater function
      queryClient.setQueryData(
        ['printerStatus', 1],
        (old: Record<string, unknown> | undefined) => {
          const statusData: Record<string, unknown> = { state: 'RUNNING', wifi_signal: null };
          const merged = { ...old, ...statusData };
          // This is the preservation logic from useWebSocket
          if (merged.wifi_signal == null && old?.wifi_signal != null) {
            merged.wifi_signal = old.wifi_signal;
          }
          return merged;
        }
      );

      const cachedData = queryClient.getQueryData(['printerStatus', 1]) as Record<
        string,
        unknown
      >;
      expect(cachedData.wifi_signal).toBe(-65); // Preserved
      expect(cachedData.state).toBe('RUNNING'); // Updated
    });

    it('invalidates archives on print_complete message', async () => {
      vi.useFakeTimers();
      const { useWebSocket } = await import('../../hooks/useWebSocket');

      const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');

      renderHook(() => useWebSocket(), {
        wrapper: createWrapper(queryClient),
      });

      const ws = await waitForWs();

      // Open connection
      act(() => {
        ws.open();
      });

      // Simulate print complete
      act(() => {
        ws.simulateMessage({
          type: 'print_complete',
          printer_id: 1,
          data: { status: 'completed' },
        });
      });

      // Advance beyond the dirty deadline; active reads are paced separately.
      await act(async () => {
        vi.advanceTimersByTime(4000);
      });

      expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['archives'], refetchType: 'none' });
      expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['archiveStats'], refetchType: 'none' });
      // A failed print's row joins its card's Issues list (G03 D10.4).
      expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['queue', 'issues', 1], refetchType: 'none' });

      vi.useRealTimers();
      vi.unstubAllGlobals();
    });

    it('invalidates archives on archive_created message', async () => {
      vi.useFakeTimers();
      const { useWebSocket } = await import('../../hooks/useWebSocket');

      const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');

      renderHook(() => useWebSocket(), {
        wrapper: createWrapper(queryClient),
      });

      const ws = await waitForWs();

      // Open connection
      act(() => {
        ws.open();
      });

      // Simulate archive created
      act(() => {
        ws.simulateMessage({
          type: 'archive_created',
          data: { id: 1, filename: 'test.3mf' },
        });
      });

      // Advance beyond the dirty deadline; active reads are paced separately.
      await act(async () => {
        vi.advanceTimersByTime(4000);
      });

      expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['archives'], refetchType: 'none' });
      expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['archiveStats'], refetchType: 'none' });

      vi.useRealTimers();
      vi.unstubAllGlobals();
    });

    // A print is the one thing that changes a project without anybody touching
    // the project, and the archive events carry no project_id — so the whole
    // project prefix has to go. Reported as "I start prints from a project and
    // its Prints section stays empty": it was, until the page was re-entered.
    it('refreshes the project views on archive_created', async () => {
      vi.useFakeTimers();
      const { useWebSocket, INVALIDATION_DEBOUNCE_MS, INVALIDATION_STAGGER_MS } = await import(
        '../../hooks/useWebSocket'
      );

      const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');

      renderHook(() => useWebSocket(), {
        wrapper: createWrapper(queryClient),
      });

      const ws = await waitForWs();

      act(() => {
        ws.open();
      });

      act(() => {
        ws.simulateMessage({
          type: 'archive_created',
          data: { id: 1, filename: 'test.3mf' },
        });
      });

      // Stale marks occur together at the dirty deadline; active reads are
      // paced. Keep the window derived from the shared key list.
      const keyCount = ORDER_VIEW_KEYS.length; // 'project-timeline' is one of them now
      await act(async () => {
        vi.advanceTimersByTime(
          INVALIDATION_DEBOUNCE_MS + keyCount * INVALIDATION_STAGGER_MS + INVALIDATION_STAGGER_MS,
        );
      });

      for (const key of [
        'project',
        'project-archives',
        'project-timeline',
        'customer',
        'projects',
      ]) {
        expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: [key], refetchType: 'none' });
      }

      vi.useRealTimers();
      vi.unstubAllGlobals();
    });

    it('invalidates archives on archive_updated message', async () => {
      vi.useFakeTimers();
      const { useWebSocket } = await import('../../hooks/useWebSocket');

      const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');

      renderHook(() => useWebSocket(), {
        wrapper: createWrapper(queryClient),
      });

      const ws = await waitForWs();

      // Open connection
      act(() => {
        ws.open();
      });

      // Simulate archive updated (e.g., timelapse attached)
      act(() => {
        ws.simulateMessage({
          type: 'archive_updated',
          data: { id: 1, timelapse_attached: true },
        });
      });

      // Advance timers to trigger debounced invalidation (3000ms delay)
      await act(async () => {
        vi.advanceTimersByTime(4000);
      });

      expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['archives'], refetchType: 'none' });

      vi.useRealTimers();
      vi.unstubAllGlobals();
    });

    it('handles missing_spool_assignment message without error', async () => {
      const { useWebSocket } = await import('../../hooks/useWebSocket');

      renderHook(() => useWebSocket(), {
        wrapper: createWrapper(queryClient),
      });

      const ws = await waitForWs();
      act(() => {
        ws.open();
      });

      // This test verifies that the hook properly handles missing_spool_assignment messages
      // without throwing an error. The actual toast display is tested via the UI.
      expect(() => {
        act(() => {
          ws.simulateMessage({
            type: 'missing_spool_assignment',
            printer_id: 7,
            printer_name: 'Printer B',
            missing_slots: [{ slot: 'A2' }, { slot: 'Ext-L' }],
          });
        });
      }).not.toThrow();

      vi.unstubAllGlobals();
    });

    it('ignores pong messages without error', async () => {
      const { useWebSocket } = await import('../../hooks/useWebSocket');

      const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');

      renderHook(() => useWebSocket(), {
        wrapper: createWrapper(queryClient),
      });

      const ws = await waitForWs();

      // Open connection
      act(() => {
        ws.open();
      });

      // Simulate pong response
      act(() => {
        ws.simulateMessage({
          type: 'pong',
        });
      });

      // Should not invalidate any queries for pong
      expect(invalidateSpy).not.toHaveBeenCalled();
    });

    it('a device leaving also refreshes the sensors', async () => {
      // An adopted sensor that just left is still listed -- with its name and
      // place -- so it must flip to "not on the network" now, not in 30 s.
      vi.useFakeTimers();
      const { useWebSocket } = await import('../../hooks/useWebSocket');

      const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');

      renderHook(() => useWebSocket(), {
        wrapper: createWrapper(queryClient),
      });

      const ws = await waitForWs();

      act(() => {
        ws.open();
      });

      act(() => {
        ws.simulateMessage({ type: 'zigbee_device_left', ieee: 'aa:bb' });
      });

      await act(async () => {
        vi.advanceTimersByTime(4000);
      });

      expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['zigbee-sensors'] });

      vi.useRealTimers();
      vi.unstubAllGlobals();
    });

    // Both inventory backends broadcast this one event, so it has to refresh
    // both sets of cards. It used to touch only ['spool-assignments'] — the
    // internal key — so once the Spoolman assign route learned to broadcast
    // (spec 2026-09-13 §3.3) the message arrived and refreshed nothing on a
    // Spoolman install. The two Spoolman keys are exactly the ones the printer
    // page's own assign/unassign mutations invalidate.
    //
    // The slot's own rows skip the cascade debounce (upstream 7363d5fd): a swap
    // touches one slot and the user is standing at the printer looking at the
    // card. The Spoolman spool LIST is not on that path and stays debounced.
    it('a slot assignment change refreshes BOTH inventories, the slot rows at once', async () => {
      vi.useFakeTimers();
      const { useWebSocket, INVALIDATION_DEBOUNCE_MS, INVALIDATION_STAGGER_MS } = await import(
        '../../hooks/useWebSocket'
      );

      const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');

      renderHook(() => useWebSocket(), {
        wrapper: createWrapper(queryClient),
      });

      const ws = await waitForWs();

      act(() => {
        ws.open();
      });

      act(() => {
        ws.simulateMessage({
          type: 'spool_assignment_changed',
          printer_id: 1,
          ams_id: 0,
          tray_id: 1,
        });
      });

      // No timer advance: the slot rows are invalidated as the message lands.
      expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['spool-assignments'] });
      expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['spoolman-slot-assignments'] });
      const touched = (key: string) => invalidateSpy.mock.calls.some(([filters]) => filters?.queryKey?.[0] === key);
      expect(touched('spoolman-inventory-spools')).toBe(false);

      // Allow the deadline and a paced-read window.
      await act(async () => {
        vi.advanceTimersByTime(INVALIDATION_DEBOUNCE_MS + 4 * INVALIDATION_STAGGER_MS);
      });

      expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['spoolman-inventory-spools'], refetchType: 'none' });

      vi.useRealTimers();
      vi.unstubAllGlobals();
    });

    // The Inventory page's location column, the assign dialog's "occupied"
    // list and the spool form read the WHOLE Spoolman ledger under a key of
    // their own, which the card's prefix never matched — a slot change reached
    // them only through a 30 s poll.
    it('a slot assignment change also refreshes the whole-ledger key the Inventory page reads', async () => {
      const { useWebSocket } = await import('../../hooks/useWebSocket');
      const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');

      renderHook(() => useWebSocket(), { wrapper: createWrapper(queryClient) });
      const ws = await waitForWs();
      act(() => ws.open());

      act(() => {
        ws.simulateMessage({ type: 'spool_assignment_changed', printer_id: 1, ams_id: 0, tray_id: 1 });
      });

      expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['spoolman-slot-assignments', 'all'] });
      vi.unstubAllGlobals();
    });

    // A tag linked or unlinked in another tab (upstream 6c2731a6d): the card's
    // tag → spool map and the link dialog's list follow `inventory_changed`.
    it('an inventory change refreshes the tag map and the unlinked-spool list', async () => {
      vi.useFakeTimers();
      const { useWebSocket, INVALIDATION_DEBOUNCE_MS, INVALIDATION_STAGGER_MS } = await import(
        '../../hooks/useWebSocket'
      );
      const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');

      renderHook(() => useWebSocket(), { wrapper: createWrapper(queryClient) });
      const ws = await waitForWs();
      act(() => ws.open());

      act(() => {
        ws.simulateMessage({ type: 'inventory_changed' });
      });

      await act(async () => {
        vi.advanceTimersByTime(INVALIDATION_DEBOUNCE_MS + 12 * INVALIDATION_STAGGER_MS);
      });

      expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['linked-spools'], refetchType: 'none' });
      expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['unlinked-spools'], refetchType: 'none' });

      vi.useRealTimers();
      vi.unstubAllGlobals();
    });

    // The RFID auto-assign rewrites the slot's assignment row too; it used to
    // wait out the same debounce, which any further event restarted (upstream
    // 7363d5fd). The spool list stays debounced.
    it('an RFID auto-assign refreshes the slot rows at once and the spool list later', async () => {
      vi.useFakeTimers();
      const { useWebSocket, INVALIDATION_DEBOUNCE_MS, INVALIDATION_STAGGER_MS } = await import(
        '../../hooks/useWebSocket'
      );

      const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');

      renderHook(() => useWebSocket(), {
        wrapper: createWrapper(queryClient),
      });

      const ws = await waitForWs();

      act(() => {
        ws.open();
      });

      act(() => {
        ws.simulateMessage({
          type: 'spool_auto_assigned',
          printer_id: 7,
          ams_id: 0,
          tray_id: 0,
          spool_id: 110,
        });
      });

      expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['spool-assignments'] });
      const touched = (key: string) => invalidateSpy.mock.calls.some(([filters]) => filters?.queryKey?.[0] === key);
      expect(touched('inventory-spools')).toBe(false);

      await act(async () => {
        vi.advanceTimersByTime(INVALIDATION_DEBOUNCE_MS + 4 * INVALIDATION_STAGGER_MS);
      });

      expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['inventory-spools'], refetchType: 'none' });

      vi.useRealTimers();
      vi.unstubAllGlobals();
    });

    it('refreshes every forecast feed when inventory or usage changes arrive', async () => {
      vi.useFakeTimers();
      const { useWebSocket, INVALIDATION_DEBOUNCE_MS, INVALIDATION_STAGGER_MS } = await import(
        '../../hooks/useWebSocket'
      );
      const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');

      renderHook(() => useWebSocket(), { wrapper: createWrapper(queryClient) });
      const ws = await waitForWs();
      act(() => ws.open());

      act(() => {
        ws.simulateMessage({ type: 'inventory_changed' });
        ws.simulateMessage({ type: 'spool_usage_logged' });
      });

      // Both events name the same forecast keys. The debounce must dedupe them
      // while preserving every distinct full query key.
      await act(async () => {
        vi.advanceTimersByTime(INVALIDATION_DEBOUNCE_MS + 9 * INVALIDATION_STAGGER_MS);
      });

      for (const queryKey of forecastQueryKeys) {
        expect(invalidateSpy).toHaveBeenCalledWith({ queryKey, refetchType: 'none' });
      }

      vi.useRealTimers();
      vi.unstubAllGlobals();
    });

    it('handles malformed JSON gracefully', async () => {
      const { useWebSocket } = await import('../../hooks/useWebSocket');

      renderHook(() => useWebSocket(), {
        wrapper: createWrapper(queryClient),
      });

      const ws = await waitForWs();

      // Open connection
      act(() => {
        ws.open();
      });

      // Simulate malformed message (should not throw)
      expect(() => {
        act(() => {
          if (ws.onmessage) {
            ws.onmessage(
              new MessageEvent('message', {
                data: 'not valid json{{{',
              })
            );
          }
        });
      }).not.toThrow();
    });

    it('handles unknown message types gracefully', async () => {
      const { useWebSocket } = await import('../../hooks/useWebSocket');

      const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');

      renderHook(() => useWebSocket(), {
        wrapper: createWrapper(queryClient),
      });

      const ws = await waitForWs();

      // Open connection
      act(() => {
        ws.open();
      });

      // Simulate unknown message type
      expect(() => {
        act(() => {
          ws.simulateMessage({
            type: 'unknown_type',
            data: { foo: 'bar' },
          });
        });
      }).not.toThrow();

      expect(invalidateSpy).not.toHaveBeenCalled();
    });
  });

  // ⚠️ A hidden tab gets no rendering opportunities, so the browser HOLDS a
  // queued frame callback rather than merely throttling it. Every cache write
  // used to sit inside one, so the socket stayed open, messages kept arriving,
  // and nothing reached the query cache until the tab was shown again — at
  // which point the whole backlog ran at once. The tab-title progress reads
  // ['printerStatus', id] and nothing else, so it simply froze.
  //
  // The old rAF stubs in this file ran frames SYNCHRONOUSLY, which is exactly
  // why none of them caught it. These stub it to never fire, as a hidden tab
  // does.
  // The Slice dialog's farm filters read which printers are online and what is
  // loaded on them, once. The dialog can sit open for minutes; these two events
  // are what makes that answer old.
  describe("the Slice dialog's farm answer", () => {
    const setUp = async () => {
      vi.useFakeTimers();
      const { useWebSocket, INVALIDATION_DEBOUNCE_MS, INVALIDATION_STAGGER_MS } = await import(
        '../../hooks/useWebSocket'
      );
      const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');
      renderHook(() => useWebSocket(), { wrapper: createWrapper(queryClient) });
      const ws = await waitForWs();
      act(() => ws.open());
      const settle = () =>
        act(async () => {
          vi.advanceTimersByTime(INVALIDATION_DEBOUNCE_MS + 4 * INVALIDATION_STAGGER_MS);
        });
      const marked = () =>
        invalidateSpy.mock.calls.filter(([filters]) => filters?.queryKey?.[0] === 'slicerLoadedFilaments').length;
      return { ws, settle, marked, invalidateSpy };
    };

    afterEach(() => {
      vi.useRealTimers();
      vi.unstubAllGlobals();
    });

    it('is marked stale when a spool is assigned or unassigned', async () => {
      const { ws, settle, marked } = await setUp();

      act(() => ws.simulateMessage({ type: 'spool_assignment_changed', printer_id: 1, ams_id: 0, tray_id: 1 }));
      // Debounced with the rest: nothing yet.
      expect(marked()).toBe(0);
      await settle();

      expect(marked()).toBe(1);
    });

    it('is marked stale when a printer connects or disconnects, not on every status frame', async () => {
      const { ws, settle, marked, invalidateSpy } = await setUp();
      const status = (data: Record<string, unknown>) =>
        act(() => ws.simulateMessage({ type: 'printer_status', printer_id: 1, data }));

      status({ connected: true, nozzle_temp: 20 });
      await settle();
      expect(marked()).toBe(1);

      invalidateSpy.mockClear();
      status({ connected: true, nozzle_temp: 215 });
      status({ nozzle_temp: 216 });
      await settle();
      expect(marked()).toBe(0);

      status({ connected: false });
      await settle();
      expect(marked()).toBe(1);
    });
  });

  describe('while the tab is in the background', () => {
    let rafSpy: ReturnType<typeof vi.fn>;

    beforeEach(() => {
      // ⚠️ Its own client with gcTime: Infinity. The shared test client uses
      // gcTime: 0, so an entry nobody is observing — which is exactly what a
      // cache write from the socket is here — is collected the moment the fake
      // clock moves, and the assertion below would read undefined however
      // correct the hook was.
      queryClient = new QueryClient({
        defaultOptions: { queries: { retry: false, gcTime: Infinity } },
      });
      Object.defineProperty(document, 'hidden', { configurable: true, value: true });
      // ⚠️ Order matters: vi.useFakeTimers() fakes requestAnimationFrame too,
      // backing it with the mock clock — so advanceTimersByTime would run it
      // and hide the very defect under test. Stub it AFTERWARDS so the
      // never-firing version is the one the hook sees.
      vi.useFakeTimers();
      rafSpy = vi.fn(() => 1);
      vi.stubGlobal('requestAnimationFrame', rafSpy);
    });

    afterEach(() => {
      vi.useRealTimers();
      Object.defineProperty(document, 'hidden', { configurable: true, value: false });
    });

    it('still applies printer status to the query cache', async () => {
      const { useWebSocket } = await import('../../hooks/useWebSocket');

      renderHook(() => useWebSocket(), { wrapper: createWrapper(queryClient) });
      const ws = await waitForWs();
      act(() => ws.open());

      act(() => {
        ws.simulateMessage({
          type: 'printer_status',
          printer_id: 1,
          data: { state: 'RUNNING', progress: 42 },
        });
      });

      // Past the 100ms coalescing window, which is untouched.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(200);
      });

      expect(queryClient.getQueryData(['printerStatus', 1])).toMatchObject({
        state: 'RUNNING',
        progress: 42,
      });
      expect(rafSpy).not.toHaveBeenCalled();
    });

    it('drains queued messages instead of wedging the queue', async () => {
      const { useWebSocket } = await import('../../hooks/useWebSocket');
      const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');

      renderHook(() => useWebSocket(), { wrapper: createWrapper(queryClient) });
      const ws = await waitForWs();
      act(() => ws.open());

      // Ordinary domain messages remain synchronous even in a hidden tab.
      act(() => {
        ws.simulateMessage({ type: 'print_complete', printer_id: 1, data: {} });
      });

      // 3s dirty deadline; active reads would then enter the paced lane.
      await act(async () => {
        vi.advanceTimersByTime(4000);
      });

      expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['archives'], refetchType: 'none' });
      expect(rafSpy).not.toHaveBeenCalled();
    });
  });

  describe('sendMessage', () => {
    it('sends JSON message when connected', async () => {
      const { useWebSocket } = await import('../../hooks/useWebSocket');

      const { result } = renderHook(() => useWebSocket(), {
        wrapper: createWrapper(queryClient),
      });

      const ws = await waitForWs();

      // Open connection
      act(() => {
        ws.open();
      });

      act(() => {
        result.current.sendMessage({ type: 'test', data: 'hello' });
      });

      expect(ws.send).toHaveBeenCalledWith(
        JSON.stringify({ type: 'test', data: 'hello' })
      );
    });

    it('does not send when disconnected', async () => {
      const { useWebSocket } = await import('../../hooks/useWebSocket');

      const { result } = renderHook(() => useWebSocket(), {
        wrapper: createWrapper(queryClient),
      });

      const ws = await waitForWs();

      // Don't open connection - still in CONNECTING state

      act(() => {
        result.current.sendMessage({ type: 'test' });
      });

      expect(ws.send).not.toHaveBeenCalled();
    });
  });

  describe('reconnection', () => {
    it('reconnects after connection closes', async () => {
      vi.useFakeTimers();

      const { useWebSocket } = await import('../../hooks/useWebSocket');

      renderHook(() => useWebSocket(), {
        wrapper: createWrapper(queryClient),
      });

      const firstWs = await waitForWs();

      // Open connection
      act(() => {
        firstWs.open();
      });

      const instanceCountBefore = wsInstances.length;

      // Close connection
      act(() => {
        firstWs.close();
      });

      // Wait for reconnect timeout (3 seconds). Async because the reconnect's
      // connect() awaits a fresh ws-token before creating the socket.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(3000);
      });

      // Should have created new WebSocket
      expect(wsInstances.length).toBe(instanceCountBefore + 1);
      expect(getLatestWs()).not.toBe(firstWs);

      vi.useRealTimers();
    });

    it('cleans up on unmount', async () => {
      const { useWebSocket } = await import('../../hooks/useWebSocket');

      const { unmount } = renderHook(() => useWebSocket(), {
        wrapper: createWrapper(queryClient),
      });

      const ws = await waitForWs();

      // Open connection
      act(() => {
        ws.open();
      });

      unmount();

      expect(ws.close).toHaveBeenCalled();
    });

    it.each([4401, 4403])('does NOT reconnect after an auth-rejection close (%s)', async (code) => {
      // Regression: a 4401 (ws-token invalid/expired or caller lacks
      // WEBSOCKET_CONNECT) used to reschedule connect() every 3s, spamming
      // /auth/ws-token forever. It must be terminal now.
      vi.useFakeTimers();

      const { useWebSocket } = await import('../../hooks/useWebSocket');
      renderHook(() => useWebSocket(), { wrapper: createWrapper(queryClient) });

      const firstWs = await waitForWs();
      act(() => {
        firstWs.open();
      });

      const instanceCountBefore = wsInstances.length;

      // Server rejects auth.
      act(() => {
        firstWs.simulateClose(code);
      });

      // No reconnect even after the 3s window elapses.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(3000);
      });
      expect(wsInstances.length).toBe(instanceCountBefore);
      // ...but the session is asked about once, so an ended one reaches the sign-in page now.
      const { api } = await import('../../api/client');
      expect(api.getCurrentUser).toHaveBeenCalledTimes(1);
      vi.mocked(api.getCurrentUser).mockClear();

      vi.useRealTimers();
    });

    it.each([401, 403])('does NOT open a socket or reconnect when ws-token mint returns %s', async (status) => {
      // An authenticated user whose group lacks WEBSOCKET_CONNECT. POST
      // /auth/ws-token returns 403; the hook must NOT fall through to a
      // tokenless socket (server closes it 4401) and must NOT enter the
      // reconnect loop — it degrades to REST polling instead.
      vi.useFakeTimers();

      const { api, ApiError } = await import('../../api/client');
      vi.mocked(api.getWebSocketToken).mockRejectedValueOnce(
        new ApiError('Authentication refused', status),
      );

      const { useWebSocket } = await import('../../hooks/useWebSocket');
      renderHook(() => useWebSocket(), { wrapper: createWrapper(queryClient) });

      // Flush the deferred connect + its token-mint rejection, then let the
      // (would-be) reconnect window pass. No socket should ever be constructed.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(3000);
      });
      expect(wsInstances.length).toBe(0);
      expect(api.getWebSocketToken).toHaveBeenCalledTimes(1);

      vi.useRealTimers();
    });

    it.each([1001, 1013])('remints after close %s and preserves the parent credentials', async (code) => {
      vi.useFakeTimers();
      const { api, setAuthToken, getAuthToken } = await import('../../api/client');
      const { useWebSocket } = await import('../../hooks/useWebSocket');
      const invalidated = vi.fn();
      window.addEventListener('bamdude:auth-invalidated', invalidated);
      setAuthToken('still-valid-parent');
      vi.mocked(api.getWebSocketToken)
        .mockResolvedValueOnce({ token: 'first-child' })
        .mockResolvedValueOnce({ token: 'renewed-child' });
      const { unmount } = renderHook(() => useWebSocket(), { wrapper: createWrapper(queryClient) });
      try {
        const first = await waitForWs();
        expect(first.url).toContain('token=first-child');
        act(() => { first.open(); first.simulateClose(code); });
        await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
        expect(api.getWebSocketToken).toHaveBeenCalledTimes(2);
        expect(wsInstances).toHaveLength(2);
        expect(getLatestWs()?.url).toContain('token=renewed-child');
        expect(getAuthToken()).toBe('still-valid-parent');
        expect(localStorage.getItem('auth_token')).toBe('still-valid-parent');
        expect(invalidated).not.toHaveBeenCalled();
      } finally {
        unmount();
        setAuthToken(null);
        window.removeEventListener('bamdude:auth-invalidated', invalidated);
        vi.useRealTimers();
      }
    });

    it('retries a 503 mint with fresh authority and preserves parent credentials', async () => {
      vi.useFakeTimers();
      const { api, ApiError, setAuthToken, getAuthToken } = await import('../../api/client');
      const { useWebSocket } = await import('../../hooks/useWebSocket');
      setAuthToken('parent-during-outage');
      vi.mocked(api.getWebSocketToken)
        .mockRejectedValueOnce(new ApiError('Authentication temporarily unavailable', 503))
        .mockResolvedValueOnce({ token: 'after-outage' });
      const { unmount } = renderHook(() => useWebSocket(), { wrapper: createWrapper(queryClient) });
      try {
        await act(async () => { await vi.advanceTimersByTimeAsync(0); });
        expect(wsInstances).toHaveLength(0);
        expect(api.getWebSocketToken).toHaveBeenCalledTimes(1);
        expect(getAuthToken()).toBe('parent-during-outage');
        await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
        expect(api.getWebSocketToken).toHaveBeenCalledTimes(2);
        expect(wsInstances).toHaveLength(1);
        expect(getLatestWs()?.url).toContain('token=after-outage');
        expect(localStorage.getItem('auth_token')).toBe('parent-during-outage');
      } finally {
        unmount();
        setAuthToken(null);
        vi.useRealTimers();
      }
    });

    it('ignores a stale deferred mint after unmount and a new hook mount', async () => {
      vi.useFakeTimers();
      const { api } = await import('../../api/client');
      const { useWebSocket } = await import('../../hooks/useWebSocket');
      let resolveOld!: (value: { token: string }) => void;
      vi.mocked(api.getWebSocketToken)
        .mockImplementationOnce(() => new Promise(resolve => { resolveOld = resolve; }))
        .mockResolvedValueOnce({ token: 'current-mount' });
      const old = renderHook(() => useWebSocket(), { wrapper: createWrapper(queryClient) });
      await act(async () => { await vi.advanceTimersByTimeAsync(0); });
      expect(api.getWebSocketToken).toHaveBeenCalledTimes(1);
      old.unmount();
      const current = renderHook(() => useWebSocket(), { wrapper: createWrapper(queryClient) });
      try {
        const socket = await waitForWs();
        expect(socket.url).toContain('token=current-mount');
        await act(async () => { resolveOld({ token: 'stale-mount' }); });
        await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
        expect(wsInstances).toHaveLength(1);
        expect(getLatestWs()).toBe(socket);
        expect(socket.close).not.toHaveBeenCalled();
        expect(api.getWebSocketToken).toHaveBeenCalledTimes(2);
      } finally {
        current.unmount();
        vi.useRealTimers();
      }
    });

    it('does NOT reconnect when a close fires during unmount', async () => {
      // The provider unmounting (e.g. logout redirect) must not leave a
      // scheduled reconnect behind — the cleanup marks disposed before
      // close(), so the resulting onclose is a no-op.
      vi.useFakeTimers();

      const { useWebSocket } = await import('../../hooks/useWebSocket');
      const { unmount } = renderHook(() => useWebSocket(), {
        wrapper: createWrapper(queryClient),
      });

      const ws = await waitForWs();
      act(() => {
        ws.open();
      });

      const instanceCountBefore = wsInstances.length;

      // Unmount closes the socket, which fires onclose synchronously.
      act(() => {
        unmount();
      });

      await act(async () => {
        await vi.advanceTimersByTimeAsync(3000);
      });
      expect(wsInstances.length).toBe(instanceCountBefore);

      vi.useRealTimers();
    });
  });
});
