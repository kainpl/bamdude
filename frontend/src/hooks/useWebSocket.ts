import { useQueryClient, type Query } from '@tanstack/react-query';
import { useCallback, useEffect, useRef, useState } from 'react';
import { api, ApiError, recordLivePrinterStatus } from '../api/client';
import { useToast } from '../contexts/ToastContext';
import { useConnection } from '../contexts/ConnectionContext';
import { useTranslation } from 'react-i18next';
import { forecastQueryKeys, inventoryLocationsQueryKey } from '../utils/inventoryQueries';
import {
  ORDER_VIEW_KEYS,
  PART_IMAGE_PURE_KEYS,
  PART_IMAGE_VIEW_KEYS,
  PRODUCT_FILE_KEYS,
  refreshPartImageRefs,
} from '../utils/queryInvalidation';
import { prioritizeLiveStatusEntries } from '../utils/liveStatusPriority';

// Confirmed invalid authority or lost websocket permission is terminal. Child
// expiry and restore use 1001; technical uncertainty uses 1013. Those retry
// with a fresh mint and retain credentials while the parent remains usable.
const WS_CLOSE_UNAUTHORIZED = 4401;
const WS_CLOSE_FORBIDDEN = 4403;
export function wsReconnectDelay(attempt: number, random = Math.random()): number {
  const ceiling = Math.min(30_000, 3_000 * 2 ** Math.min(attempt, 4));
  return Math.round(ceiling * (0.75 + 0.25 * random));
}
const STATUS_CACHE_APPLY_CHUNK_SIZE = 10;
type DebouncedQueryKey = readonly unknown[];
type DirtyPrefix = { key: DebouncedQueryKey; first: number; last: number; generation: number };
/** What `part_images_changed` events asked of the pictures since the last flush (spec
 *  procurement-stock-images R6a): the products the STRUCTURAL ones named, or `all` when one did not say. */
type PartImageWork = { first: number; last: number; structural: Set<number>; all: boolean };
type InvalidationJob = { query: Query; generation: number };
type RunningInvalidation = { query: Query; startedGeneration: number };
type StatusPatch = { data: Record<string, unknown>; revision: number };
type StatusBarrier = { target: Map<number, number>; ack: () => void };

/** Only farm reads participate in our resume policy. Other screens retain
 * TanStack's ordinary stale-on-focus behaviour (notably Inventory). */
function farmResumeAgeMs(key: readonly unknown[]): number | null {
  switch (key[0]) {
    case 'queue': return key[1] === 'issues' ? 30_000 : 10_000;
    case 'auto-queue': return key[1] === 'summary' ? 5_000 : 15_000;
    case 'queues': return 15_000;
    case 'queue-forecast': return 30_000;
    case 'usage-projection': return 30_000;
    case 'printableObjects': return 5_000;
    case 'printerStatus': return 30_000;
    default: return null;
  }
}

/** Prefixes become stale at min(last event + debounce, first event + maxWait).
 * Only active exact queries then enter the paced HTTP lane; these constants
 * are exported so tests can derive their windows as key families grow. */
export const INVALIDATION_DEBOUNCE_MS = 3000;
export const INVALIDATION_STAGGER_MS = 500;
export const INVALIDATION_MAX_WAIT_MS = 5000;
export const INVALIDATION_MAX_ACTIVE_READS = 4;

interface WebSocketMessage {
  type: string;
  printer_id?: number;
  data?: Record<string, unknown>;
  printer_name?: string;
  missing_slots?: Array<{ slot?: string }>;
  // Filament shortfall announced at dispatch — informative, the print is going.
  print_name?: string;
  shortfalls?: Array<{ slot?: string; needed?: number; available?: number; missing?: number }>;
  // Spool-assignment read-back verification (upstream #2582).
  slot?: string;
  verified?: boolean;
  kprofile_applied?: boolean;
  saw_tray?: boolean;
  // Zigbee coordinator events (backend: services/zigbee/coordinator.py).
  ieee?: string;
  device?: Record<string, unknown>;
  state?: string;
  reason?: string | null;
  bootstrap_id?: string;
}

export function useWebSocket() {
  const wsRef = useRef<WebSocket | null>(null);
  const reconnectTimeoutRef = useRef<number | null>(null);
  const reconnectFailuresRef = useRef(0);
  // Set true by the effect cleanup so a close event fired *during* unmount
  // can't schedule a reconnect after the provider is gone (the old code closed
  // the socket, whose ws.onclose then set a *fresh* reconnect timeout — a
  // leaked reconnect that kept minting ws-tokens post-logout).
  const disposedRef = useRef(false);
  const connectingRef = useRef(false);
  const generationRef = useRef(0);
  const queryClient = useQueryClient();
  const [isConnected, setIsConnectedLocal] = useState(false);
  const { setIsConnected: setIsConnectedShared } = useConnection();
  // Single setter that updates both the local hook state (used by callers
  // who consume `useWebSocket` directly) and the shared ConnectionContext
  // (used by indicators / banners across the tree).
  const setIsConnected = useCallback((connected: boolean) => {
    setIsConnectedLocal(connected);
    setIsConnectedShared(connected);
  }, [setIsConnectedShared]);
  // Exposes the current connection's "send a ping right now" hook to code
  // outside the connect() closure (specifically the visibility handler).
  // Re-set on every connect, cleared on every close.
  const sendPingRef = useRef<(() => void) | null>(null);
  // The catch-up of the mounted reads (`resumeReads`, set by the effect below), for
  // the socket's comeback. `serverLostRef` is set when the connection is lost (a
  // close, a failed token mint) and spent by the first visible catch-up once a
  // socket is open again.
  const resumeReadsRef = useRef<(() => void) | null>(null);
  const serverLostRef = useRef(false);
  const lastMissingSpoolWarningRef = useRef<Map<number, string>>(new Map());
  const lastFilamentDeficitRef = useRef<Map<number, string>>(new Map());
  const { showToast } = useToast();
  const { t } = useTranslation();

  // Debounce invalidations to prevent rapid re-render cascades
  const pendingInvalidations = useRef<Map<string, DirtyPrefix>>(new Map());
  const dirtyGenerationRef = useRef(0);
  const invalidationTimeoutRef = useRef<number | null>(null);
  const invalidationJobsRef = useRef<Map<string, InvalidationJob>>(new Map());
  const invalidationRunningRef = useRef<Map<string, RunningInvalidation>>(new Map());
  const invalidationSatisfiedRef = useRef<Map<string, number>>(new Map());
  const invalidationRunnerRef = useRef<number | null>(null);
  const invalidationReadsRef = useRef(0);
  const nextInvalidationStartRef = useRef(0);
  // The pictures' share of the debounce (spec procurement-stock-images R6a, consilium O13): spent at
  // a flush in ONE pass, never per event — and never a job of the paced lane, which reads its jobs
  // one at a time and would turn one batch of part pictures into a request per part.
  const partImageWorkRef = useRef<PartImageWork | null>(null);

  // Throttle printer status updates to prevent freeze during rapid messages
  const pendingPrinterStatus = useRef<Map<number, StatusPatch>>(new Map());
  // The last `connected` each printer's status frames stated, to tell the edge.
  const printerConnectedRef = useRef<Map<number, boolean>>(new Map());
  const printerStatusTimeoutRef = useRef<number | null>(null);
  const statusApplyInProgressRef = useRef(false);
  const statusEpochRef = useRef(0);
  const statusRevisionRef = useRef(0);
  const receivedStatusRef = useRef<Map<number, number>>(new Map());
  const appliedStatusRef = useRef<Map<number, number>>(new Map());
  const statusBarriersRef = useRef<StatusBarrier[]>([]);
  const statusYieldResolveRef = useRef<(() => void) | null>(null);
  const statusYieldTimerRef = useRef<number | null>(null);

  // Use ref for handleMessage to avoid stale closure in connect
  const handleMessageRef = useRef<(message: WebSocketMessage) => void>(() => {});

  const resolveStatusBarriers = useCallback(() => {
    statusBarriersRef.current = statusBarriersRef.current.filter(barrier => {
      if (Array.from(barrier.target).some(([id, revision]) => (appliedStatusRef.current.get(id) ?? 0) < revision)) return true;
      barrier.ack();
      return false;
    });
  }, []);

  const resetStatusWork = useCallback(() => {
    statusEpochRef.current += 1;
    if (printerStatusTimeoutRef.current !== null) clearTimeout(printerStatusTimeoutRef.current);
    printerStatusTimeoutRef.current = null;
    if (statusYieldTimerRef.current !== null) clearTimeout(statusYieldTimerRef.current);
    statusYieldTimerRef.current = null;
    statusYieldResolveRef.current?.();
    statusYieldResolveRef.current = null;
    pendingPrinterStatus.current.clear();
    receivedStatusRef.current.clear();
    appliedStatusRef.current.clear();
    statusBarriersRef.current = [];
    statusApplyInProgressRef.current = false;
  }, []);

  const applyPendingPrinterStatus = useCallback(async () => {
    if (statusApplyInProgressRef.current) return;
    if (printerStatusTimeoutRef.current) clearTimeout(printerStatusTimeoutRef.current);
    printerStatusTimeoutRef.current = null;
    const epoch = statusEpochRef.current;
    const owner = generationRef.current;
    statusApplyInProgressRef.current = true;
    try {
      // Fix the round's IDs so continuous visible-printer traffic cannot starve
      // an offscreen printer. Read each *current* patch at the moment of commit.
      let ids = Array.from(pendingPrinterStatus.current.keys());
      while (ids.length > 0 && !disposedRef.current && epoch === statusEpochRef.current && owner === generationRef.current) {
        const prioritized = prioritizeLiveStatusEntries(ids.map(id => [id, pendingPrinterStatus.current.get(id)] as const));
        const chunk = prioritized.slice(0, STATUS_CACHE_APPLY_CHUNK_SIZE).map(([id]) => id);
        const selected = new Set(chunk);
        ids = ids.filter(id => !selected.has(id));
        for (const id of chunk) {
          if (disposedRef.current || epoch !== statusEpochRef.current || owner !== generationRef.current) return;
          const patch = pendingPrinterStatus.current.get(id);
          if (!patch) continue;
          pendingPrinterStatus.current.delete(id);
          queryClient.setQueryData(['printerStatus', id], (old: Record<string, unknown> | undefined) => {
            const merged = { ...old, ...patch.data };
            if (merged.wifi_signal == null && old?.wifi_signal != null) merged.wifi_signal = old.wifi_signal;
            return merged;
          });
          appliedStatusRef.current.set(id, patch.revision);
        }
        resolveStatusBarriers();
        if (ids.length > 0) {
          await new Promise<void>(resolve => {
            statusYieldResolveRef.current = resolve;
            statusYieldTimerRef.current = window.setTimeout(() => {
              statusYieldTimerRef.current = null;
              statusYieldResolveRef.current = null;
              resolve();
            }, 0);
          });
        }
      }
    } catch {
      // A failed cache write must never produce a successful bootstrap ACK.
      // Reconnect for a fresh snapshot rather than retrying a poisoned batch.
      if (epoch === statusEpochRef.current && owner === generationRef.current) {
        if (import.meta.env.MODE !== 'test') console.warn('[WebSocket] Status cache apply failed; reconnecting');
        resetStatusWork();
        wsRef.current?.close();
      }
    } finally {
      if (epoch === statusEpochRef.current && owner === generationRef.current) {
        statusApplyInProgressRef.current = false;
        // New arrivals during the fixed round start another round, not an
        // unbounded extension of the current one.
        if (pendingPrinterStatus.current.size > 0 && !printerStatusTimeoutRef.current) {
          printerStatusTimeoutRef.current = window.setTimeout(() => {
            printerStatusTimeoutRef.current = null;
            void applyPendingPrinterStatus();
          }, 0);
        }
      }
    }
  }, [queryClient, resolveStatusBarriers, resetStatusWork]);

  const connect = useCallback(async () => {
    if (disposedRef.current || connectingRef.current || wsRef.current?.readyState === WebSocket.OPEN || wsRef.current?.readyState === WebSocket.CONNECTING) {
      return;
    }
    connectingRef.current = true;
    const generation = generationRef.current;
    const connectStarted = performance.now();
    let tokenMs = 0;

    // GHSA-r2qv follow-up: /api/v1/ws now requires a short-lived token (the
    // HTTP auth middleware can't gate the WebSocket upgrade). Mint one per
    // (re)connect — tokens are reusable for 60 min, so a fresh fetch on each
    // reconnect also transparently recovers from a 4401 expired-token close.
    let token: string;
    try {
      ({ token } = await api.getWebSocketToken());
      tokenMs = Math.round(performance.now() - connectStarted);
    } catch (err) {
      if (disposedRef.current || generation !== generationRef.current) return;
      // A 401/403 from the token mint is an AUTH decision, not a transient
      // blip — retrying forever would hammer /auth/ws-token:
      //   401 — the JWT expired. ``request()`` already cleared it and
      //         dispatched ``bamdude:auth-invalidated``, so AuthContext is
      //         redirecting to /login and this provider is about to unmount.
      //   403 — the user is validly logged in but their group lacks
      //         WEBSOCKET_CONNECT. They stay logged in; live updates simply
      //         degrade to the REST polling the query cache already does.
      // Either way: do NOT reconnect. A network/5xx error is not auth — keep
      // bounded exponential backoff so a transient outage recovers (auth-disabled
      // deployments never reach the ws-token gate).
      const status = err instanceof ApiError ? err.status : 0;
      if (status === 401 || status === 403) {
        return;
      }
      if (import.meta.env.MODE !== 'test') {
        console.warn('[WebSocket] Could not obtain connection token; retrying');
      }
      serverLostRef.current = true;
      reconnectTimeoutRef.current = window.setTimeout(() => {
        connect();
      }, wsReconnectDelay(reconnectFailuresRef.current++));
      return;
    } finally {
      if (generation === generationRef.current) connectingRef.current = false;
    }

    if (disposedRef.current || generation !== generationRef.current) {
      return;
    }

    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const wsUrl = `${protocol}//${window.location.host}/api/v1/ws?token=${encodeURIComponent(token)}`;

    const socketStarted = performance.now();
    const ws = new WebSocket(wsUrl);
    let socketOpened = 0;
    let firstStatusMs: number | null = null;
    const acknowledgedMarkers = new Set<string>();

    let pingInterval: number | null = null;
    // Pong-timeout watchdog: every ping starts a 10 s timer that's cleared
    // when the next pong arrives. If the timer expires, the socket is
    // considered silently dead (common when a backgrounded tab gets
    // throttled or when the OS suspends the connection without notifying
    // us via onclose) and we close → triggers the standard reconnect.
    let pongTimeout: number | null = null;

    const armPongTimeout = () => {
      if (pongTimeout) clearTimeout(pongTimeout);
      pongTimeout = window.setTimeout(() => {
        if (import.meta.env.MODE !== 'test') {
          console.warn('[WebSocket] No pong within 10s – closing dead socket');
        }
        try {
          ws.close();
        } catch {
          // Already closed; onclose handler will reconnect.
        }
      }, 10000);
    };

    const clearPongTimeout = () => {
      if (pongTimeout) {
        clearTimeout(pongTimeout);
        pongTimeout = null;
      }
    };

    const sendPing = () => {
      if (ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ type: 'ping' }));
        armPongTimeout();
      }
    };

    ws.onopen = () => {
      if (wsRef.current !== ws) return;
      socketOpened = performance.now();
      if (import.meta.env.MODE !== 'test') console.log('[WebSocket] Connected');
      setIsConnected(true);
      // Expose the on-demand ping for the visibility handler.
      sendPingRef.current = sendPing;
      // Start ping interval — server replies with type='pong'.
      pingInterval = window.setInterval(sendPing, 30000);
      // The server is back: what failed while it was gone is read again.
      if (serverLostRef.current) resumeReadsRef.current?.();
    };

    ws.onmessage = (event) => {
      if (wsRef.current !== ws) return;
      try {
        const message: WebSocketMessage = JSON.parse(event.data);
        if (message.type === 'initial_status_complete' && message.bootstrap_id) {
          if (acknowledgedMarkers.has(message.bootstrap_id)) return;
          acknowledgedMarkers.add(message.bootstrap_id);
          const markerAt = performance.now();
          const owner = generationRef.current;
          const epoch = statusEpochRef.current;
          statusBarriersRef.current.push({
            target: new Map(receivedStatusRef.current),
            ack: () => {
              if (disposedRef.current || owner !== generationRef.current || epoch !== statusEpochRef.current || wsRef.current !== ws || ws.readyState !== WebSocket.OPEN) return;
              reconnectFailuresRef.current = 0;
              ws.send(JSON.stringify({
                type: 'initial_status_applied', bootstrap_id: message.bootstrap_id,
                connect_ms: Math.round(performance.now() - connectStarted),
                token_ms: tokenMs,
                socket_open_ms: Math.round(socketOpened - socketStarted),
                first_status_ms: firstStatusMs,
                marker_to_cache_ms: Math.round(performance.now() - markerAt),
              }));
            },
          });
          resolveStatusBarriers();
          if (pendingPrinterStatus.current.size > 0) void applyPendingPrinterStatus();
          return;
        }
        // Pong from the server clears the watchdog. Don't queue or render —
        // it's keepalive plumbing, not user-visible state.
        if (message.type === 'pong') {
          clearPongTimeout();
          reconnectFailuresRef.current = 0;
          return;
        }
        // Handle printer_status directly (already throttled) to avoid queue delays
        // This prevents the "timelapse" effect where status updates are applied slowly
        if (message.type === 'printer_status' && message.printer_id !== undefined && message.data) {
          if (firstStatusMs === null) firstStatusMs = Math.round(performance.now() - socketOpened);
          try {
            recordLivePrinterStatus(message.printer_id, message.data);
            handleMessageRef.current(message);
          } catch {
            // A failed status admission cannot be acknowledged as applied.
            ws.close();
          }
        } else {
          // Ordinary domain effects have always been synchronous for normal
          // socket frames; the old 16 ms queue only ran on reentrancy.
          handleMessageRef.current(message);
        }
      } catch {
        // Ignore parse errors
      }
    };

    ws.onclose = (event) => {
      if (import.meta.env.MODE !== 'test') console.log('[WebSocket] Closed', event.code, event.reason);
      if (pingInterval) {
        clearInterval(pingInterval);
        pingInterval = null;
      }
      clearPongTimeout();
      if (wsRef.current !== ws) return;
      resetStatusWork();
      sendPingRef.current = null;
      setIsConnected(false);
      wsRef.current = null;

      // Don't reconnect after an auth rejection (4401) or once the provider has
      // unmounted — both would just respawn the /auth/ws-token loop. A 4401 is
      // terminal (needs a fresh login, which remounts us); every other close
      // code is treated as a network drop and gets bounded backoff.
      if (disposedRef.current) return;
      if (event.code === WS_CLOSE_UNAUTHORIZED || event.code === WS_CLOSE_FORBIDDEN) {
        // The server closed the socket on an auth decision. Ask once over REST whether the
        // session still stands: an ended one answers 401, which the client turns into the
        // sign-in page at once, instead of a tab that looks signed in on stale data until
        // some page happens to poll. A session that stands stays on REST polling, as above.
        void api.getCurrentUser().catch(() => { /* the 401 path has already signed the tab out */ });
        return;
      }

      serverLostRef.current = true;
      // A healthy pong/bootstrap resets the sequence; onopen alone does not.
      reconnectTimeoutRef.current = window.setTimeout(() => {
        connect();
      }, wsReconnectDelay(reconnectFailuresRef.current++));
    };

    ws.onerror = (error) => {
      if (import.meta.env.MODE !== 'test') console.error('[WebSocket] Error', error);
      ws.close();
    };

    wsRef.current = ws;
  }, [setIsConnected, applyPendingPrinterStatus, resolveStatusBarriers, resetStatusWork]);

  // Throttled printer status update - coalesces rapid updates per printer.
  //
  // ⚠️ These cache writes used to happen inside a requestAnimationFrame. A
  // hidden tab gets no rendering opportunities, so the browser HOLDS queued
  // frame callbacks rather than merely throttling them: the socket stayed
  // open, messages kept arriving, and every write parked in a pending frame
  // until the tab was shown again — at which point they all ran at once. That
  // froze the tab-title progress (it reads this key and nothing else) and
  // stalled every other live view.
  //
  // The 100ms coalescing below is what prevented the original render cascade;
  // the frame callback only ever deferred each write by ~16ms, so it is gone.
  // ⚠️ NOT made visibility-aware instead: a frame scheduled just before the
  // tab was hidden would fire after the writes that took the hidden path, and
  // clobber newer status with older.
  const throttledPrinterStatusUpdate = useCallback((printerId: number, data: Record<string, unknown>) => {
    // Merge with any pending data for this printer
    const existing = pendingPrinterStatus.current.get(printerId);
    const revision = ++statusRevisionRef.current;
    receivedStatusRef.current.set(printerId, revision);
    pendingPrinterStatus.current.set(printerId, { data: { ...existing?.data, ...data }, revision });

    // Schedule update if not already scheduled
    if (!printerStatusTimeoutRef.current && !statusApplyInProgressRef.current) {
      printerStatusTimeoutRef.current = window.setTimeout(applyPendingPrinterStatus, 100);
    }
  }, [applyPendingPrinterStatus]);

  // One paced lane for WS-triggered reads. Query hashes dedupe overlapping
  // prefixes; a running/polling read is never canceled to satisfy a new event.
  const pumpInvalidationJobs = useCallback(() => {
    if (disposedRef.current || invalidationRunnerRef.current !== null) return;
    if (invalidationJobsRef.current.size === 0) return;
    const delay = Math.max(0, nextInvalidationStartRef.current - performance.now());
    if (delay > 0) {
      invalidationRunnerRef.current = window.setTimeout(() => {
        invalidationRunnerRef.current = null;
        pumpInvalidationJobs();
      }, delay);
      return;
    }
    if (invalidationReadsRef.current >= INVALIDATION_MAX_ACTIVE_READS) return;
    for (const [hash, queued] of invalidationJobsRef.current) {
      const query = queryClient.getQueryCache().get(hash);
      if (!query || query !== queued.query || !query.isActive() || query.isDisabled()) {
        invalidationJobsRef.current.delete(hash);
        continue;
      }
      if (document.visibilityState === 'hidden' && farmResumeAgeMs(query.queryKey) !== null) continue;
      if (query.state.fetchStatus !== 'idle') continue;
      invalidationJobsRef.current.delete(hash);
      invalidationRunningRef.current.set(hash, { query, startedGeneration: dirtyGenerationRef.current });
      invalidationReadsRef.current += 1;
      nextInvalidationStartRef.current = performance.now() + INVALIDATION_STAGGER_MS;
      const owner = generationRef.current;
      void queryClient.refetchQueries({ queryKey: query.queryKey, exact: true, type: 'active' }, { cancelRefetch: false })
        .catch(() => { /* Normal query error remains visible in TanStack state. */ })
        .finally(() => {
          if (owner !== generationRef.current || disposedRef.current) return;
          if (query.state.error == null) {
            invalidationSatisfiedRef.current.set(hash, Math.max(
              invalidationSatisfiedRef.current.get(hash) ?? 0,
              invalidationRunningRef.current.get(hash)?.startedGeneration ?? 0,
            ));
          }
          invalidationRunningRef.current.delete(hash);
          invalidationReadsRef.current -= 1;
          pumpInvalidationJobs();
        });
      break;
    }
    const hasReadyJob = Array.from(invalidationJobsRef.current.values()).some(job =>
      job.query.state.fetchStatus === 'idle'
      && !(document.visibilityState === 'hidden' && farmResumeAgeMs(job.query.queryKey) !== null));
    if (hasReadyJob && invalidationReadsRef.current < INVALIDATION_MAX_ACTIVE_READS && invalidationRunnerRef.current === null) {
      invalidationRunnerRef.current = window.setTimeout(() => {
        invalidationRunnerRef.current = null;
        pumpInvalidationJobs();
      }, INVALIDATION_STAGGER_MS);
    }
  }, [queryClient]);

  const flushDueInvalidations = useCallback(() => {
    if (invalidationTimeoutRef.current !== null) clearTimeout(invalidationTimeoutRef.current);
    invalidationTimeoutRef.current = null;
    if (disposedRef.current) return;
    const now = performance.now();
    let nextDue = Infinity;
    for (const [id, dirty] of pendingInvalidations.current) {
      const due = Math.min(dirty.last + INVALIDATION_DEBOUNCE_MS, dirty.first + INVALIDATION_MAX_WAIT_MS);
      if (due > now) { nextDue = Math.min(nextDue, due); continue; }
      pendingInvalidations.current.delete(id);
      // Mark stale now; active network reads enter the paced lane below.
      void queryClient.invalidateQueries({ queryKey: dirty.key, refetchType: 'none' });
      for (const query of queryClient.getQueryCache().findAll({ queryKey: dirty.key, type: 'active' })) {
        if (query.isDisabled()) continue;
        if ((invalidationSatisfiedRef.current.get(query.queryHash) ?? 0) >= dirty.generation) continue;
        const running = invalidationRunningRef.current.get(query.queryHash);
        if (running && running.startedGeneration >= dirty.generation) continue;
        const queued = invalidationJobsRef.current.get(query.queryHash);
        if (queued) queued.generation = Math.max(queued.generation, dirty.generation);
        else invalidationJobsRef.current.set(query.queryHash, { query, generation: dirty.generation });
      }
    }
    const pictures = partImageWorkRef.current;
    if (pictures) {
      const due = Math.min(pictures.last + INVALIDATION_DEBOUNCE_MS, pictures.first + INVALIDATION_MAX_WAIT_MS);
      if (due > now) {
        nextDue = Math.min(nextDue, due);
      } else {
        // Taken whole before it is spent: an event that arrives meanwhile starts the next one.
        partImageWorkRef.current = null;
        refreshPartImageRefs(
          queryClient,
          pictures.all ? 'all' : pictures.structural.size > 0 ? pictures.structural : undefined,
        );
      }
    }
    if (nextDue < Infinity) {
      invalidationTimeoutRef.current = window.setTimeout(flushDueInvalidations, Math.max(0, nextDue - performance.now()));
    }
    pumpInvalidationJobs();
  }, [queryClient, pumpInvalidationJobs]);

  // Full TanStack keys are essential: forecast sibling prefixes are distinct.
  const debouncedInvalidate = useCallback((...queryKeys: Array<string | DebouncedQueryKey>) => {
    const now = performance.now();
    for (const queryKey of queryKeys) {
      const key = typeof queryKey === 'string' ? [queryKey] : queryKey;
      const id = JSON.stringify(key);
      const existing = pendingInvalidations.current.get(id);
      pendingInvalidations.current.set(id, { key, first: existing?.first ?? now, last: now, generation: ++dirtyGenerationRef.current });
    }
    if (invalidationTimeoutRef.current !== null) clearTimeout(invalidationTimeoutRef.current);
    const dues = Array.from(pendingInvalidations.current.values(), dirty =>
      Math.min(dirty.last + INVALIDATION_DEBOUNCE_MS, dirty.first + INVALIDATION_MAX_WAIT_MS));
    const pictures = partImageWorkRef.current;
    if (pictures) dues.push(Math.min(pictures.last + INVALIDATION_DEBOUNCE_MS, pictures.first + INVALIDATION_MAX_WAIT_MS));
    const firstDue = Math.min(...dues);
    invalidationTimeoutRef.current = window.setTimeout(flushDueInvalidations, Math.max(0, firstDue - now));
  }, [flushDueInvalidations]);

  /** One `part_images_changed` for the pictures: `null` — a picture-only change; the products a
   *  structural one named; `all` — a structural one that did not say. Spent at the next flush,
   *  whose timer the caller's `debouncedInvalidate` sets. */
  const queuePartImageRefresh = useCallback((structural: readonly number[] | 'all' | null) => {
    const now = performance.now();
    const work = partImageWorkRef.current ?? { first: now, last: now, structural: new Set<number>(), all: false };
    work.last = now;
    if (structural === 'all') work.all = true;
    else if (structural) for (const id of structural) work.structural.add(id);
    partImageWorkRef.current = work;
  }, []);

  // A slot's own rows skip the cascade debounce above (upstream 7363d5fd). The
  // debounce exists for print completion, where one event fans out across half
  // the app; a spool swap touches one slot and the user is standing at the
  // printer looking at the card, and every further event restarted the wait.
  // Both inventory backends' keys: TanStack refetches only the active ones.
  const invalidateSlotQueries = useCallback(() => {
    queryClient.invalidateQueries({ queryKey: ['spool-assignments'] });
    queryClient.invalidateQueries({ queryKey: ['spoolman-slot-assignments'] });
    // The whole ledger, read by the Inventory page's location column, the
    // assign dialog's "occupied" list and the spool form — a key of its own
    // that the card's prefix does not match.
    queryClient.invalidateQueries({ queryKey: ['spoolman-slot-assignments', 'all'] });
  }, [queryClient]);

  /**
   * Everything a project page reads that a print moves.
   *
   * ⚠️ A print is the one thing that changes a project's data without anybody
   * touching the project. The archive events carry no ``project_id``, so the
   * whole prefix is invalidated — that costs almost nothing off a project
   * page, because TanStack only refetches *active* queries and these seven
   * (`ORDER_VIEW_KEYS` plus `project-timeline`) are mounted nowhere else —
   * except the sidebar's `['projects', 'nav-badges']`, mounted on every page:
   * one COUNT per print event, which is how its active-orders badge follows
   * the farm.
   *
   * ⚠️ On a project page it is NOT free: `project-plan` is refetched by a
   * print finishing on any printer in the farm, and `PlanBlock` therefore
   * reseeds the operator's counts on the plan's CONTENT rather than on the
   * fact of a refetch. Adding a key here that carries unsaved edits needs the
   * same treatment.
   *
   * Kept as one list rather than repeated per case: the three archive events
   * below all answer the same question, and three copies drift. Reported as
   * "I start prints from a project and its Prints section stays empty" — it
   * was, until the page was left and re-entered.
   *
   * ⚠️ **The keys come from `ORDER_VIEW_KEYS`, the calls do not.** Every
   * other order mutation calls `invalidateOrderViews`; this one uses bounded
   * dirty deadlines and a paced active-read lane instead. It walks that same
   * list — one list, no second copy to drift. `project-timeline` is in it
   * since the order journal (spec workshop-order-stage): every order mutation
   * writes a timeline line now, and a print is a timeline event as before.
   */
  const invalidateProjectViews = useCallback(() => {
    for (const key of ORDER_VIEW_KEYS) debouncedInvalidate(key);
  }, [debouncedInvalidate]);

  const handleMessage = useCallback((message: WebSocketMessage) => {
    // Filament Calibration wizard events (m062 / Plan 2). Routed to a
    // CustomEvent so the useFilamentCalibration hook can advance its
    // step machine, plus a query invalidation so resume-banner data stays
    // fresh. Skipped by the switch below to avoid unknown-type warnings.
    if (message.type?.startsWith('calibration.')) {
      queryClient.invalidateQueries({ queryKey: ['calibration', 'sessions'] });
      if (message.printer_id != null) {
        queryClient.invalidateQueries({
          queryKey: ['calibration', 'awaiting', message.printer_id],
        });
      }
      window.dispatchEvent(new CustomEvent('calibration-event', { detail: message }));
      return;
    }

    if (message.type === 'firmware_batch_progress') {
      queryClient.invalidateQueries({ queryKey: ['firmware-active-batches'] });
      queryClient.invalidateQueries({ queryKey: ['firmware-batch'] });
      queryClient.invalidateQueries({ queryKey: ['firmware-batches'] });
      return;
    }

    switch (message.type) {
      case 'printer_status':
        if (message.printer_id !== undefined && message.data) {
          throttledPrinterStatusUpdate(message.printer_id, message.data);
          // A printer that came online or went offline changes what the Slice
          // dialog's farm filters offer. Only the edge counts — status frames
          // arrive with every temperature change — and the first sight of a
          // printer is an edge too: what it was before is not known.
          const connected = (message.data as { connected?: unknown }).connected;
          if (typeof connected === 'boolean' && printerConnectedRef.current.get(message.printer_id) !== connected) {
            printerConnectedRef.current.set(message.printer_id, connected);
            debouncedInvalidate('slicerLoadedFilaments');
          }
        }
        break;

      case 'print_start':
        // Printer status needs the REST-only object count; coalesce it with
        // queue effects instead of starting a hidden-tab HTTP read.
        if (message.printer_id !== undefined) {
          debouncedInvalidate(['printerStatus', message.printer_id]);
          // Update queue data (status, current print)
          debouncedInvalidate('queues');
          debouncedInvalidate(['queue', message.printer_id], ['queue', 'all'], ['queue', 'summary'], 'queue-forecast', 'project-queue');
        }
        break;

      case 'farm_startup_changed':
        void queryClient.invalidateQueries({ queryKey: ['farm-startup'] });
        break;
      case 'queue_changed':
        debouncedInvalidate('print-state-issues');
        // Auto-queue promotion creates a per-printer row in a scheduler
        // transaction, not through this tab's mutation. Refresh only the
        // affected card plus farm-wide aggregate views immediately; polling is
        // the disconnected-socket fallback, not the primary update path.
        // The Issues list of an open card (`['queue', 'issues', queueId]`) is not under
        // `['queue', printerId]`: a row that just failed, was cancelled or skipped by the
        // scheduler shows there now, not on its 30 s poll (G03 D10.4). A queue's id is its printer's.
        if (message.printer_id !== undefined) {
          debouncedInvalidate(['queue', message.printer_id], ['queue', 'issues', message.printer_id]);
        } else {
          debouncedInvalidate(['queue', 'issues']);
        }
        debouncedInvalidate(['queue', 'all'], ['queue', 'summary'], 'queues', 'queue-forecast', 'auto-queue', 'project-queue');
        // The «To do» list (G02 N15): a job the scheduler started, staged or held is no longer, or newly, there.
        debouncedInvalidate('queue-todo');
        break;

      case 'stagger_changed':
        // Stagger slots are owned by the scheduler process, so no browser
        // mutation can update the banner when one becomes available.
        queryClient.invalidateQueries({ queryKey: ['stagger-state'] });
        break;

      case 'filament_deficit': {
        // Informative only — the print is already running. The decision was to
        // warn, never to gate: a farm finishes a spool mid-plate on purpose.
        if (message.printer_id === undefined || !Array.isArray(message.shortfalls)) {
          break;
        }
        const worst = message.shortfalls
          .filter((s) => s && typeof s.slot === 'string')
          .sort((a, b) => (b.missing ?? 0) - (a.missing ?? 0))[0];
        if (!worst) break;

        // Same de-duplication as the spool-assignment toast below: the socket
        // can redeliver, and a warning repeated is a warning ignored.
        const signature = `${worst.slot}|${worst.missing}`;
        if (lastFilamentDeficitRef.current.get(message.printer_id) === signature) {
          break;
        }
        lastFilamentDeficitRef.current.set(message.printer_id, signature);

        showToast(
          t('printers.toast.filamentDeficit', {
            printer: message.printer_name || `Printer ${message.printer_id}`,
            slot: worst.slot,
            missing: worst.missing,
          }),
          'warning',
        );
        break;
      }

      case 'missing_spool_assignment': {
        if (message.printer_id === undefined || !Array.isArray(message.missing_slots)) {
          break;
        }

        const missingSlotLabels = message.missing_slots
          .map((slot) => (slot && typeof slot.slot === 'string' ? slot.slot : 'Unknown'))
          .filter((slot) => slot.length > 0);

        if (missingSlotLabels.length === 0) {
          lastMissingSpoolWarningRef.current.delete(message.printer_id);
          break;
        }

        const signature = missingSlotLabels.join('|');
        if (lastMissingSpoolWarningRef.current.get(message.printer_id) === signature) {
          break;
        }
        lastMissingSpoolWarningRef.current.set(message.printer_id, signature);

        const printerName = message.printer_name || `Printer ${message.printer_id}`;
        const toastMsg = t('printers.toast.missingSpoolAssignment', {
          printer: printerName,
          slots: missingSlotLabels.join(', '),
        });
        showToast(toastMsg, 'warning');
        break;
      }

      case 'print_complete':
        // Don't invalidate printerStatus here - it causes re-render cascade and browser freeze
        // The printer_status websocket messages will naturally update the status
        debouncedInvalidate('archives');
        debouncedInvalidate('archiveStats');
        invalidateProjectViews();
        // Update queue data (counters, status, pending items)
        debouncedInvalidate('queues');
        if (message.printer_id !== undefined) {
          debouncedInvalidate(['queue', message.printer_id], ['queue', 'all'], ['queue', 'summary'], 'queue-forecast');
          // A failed print's row joins this card's Issues list (G03 D10.4).
          debouncedInvalidate(['queue', 'issues', message.printer_id]);
          // Calibration wizard's active-session list + bound session query
          // need to refetch immediately after a print-complete so the
          // running-step page picks up the lazy-reconciled status flip
          // (running → awaiting_user_input / saved / failed / cancelled)
          // without waiting for its own poll interval. Backend's
          // ``broadcast_calibration_event`` also fires once reconcile
          // runs, but invalidating here covers the case where the
          // reconcile call itself races against this WS arrival.
          queryClient.invalidateQueries({
            queryKey: ['calibration', 'active', message.printer_id],
          });
          queryClient.invalidateQueries({ queryKey: ['calibration', 'session'] });
        }
        break;

      case 'print_paused': {
        // Backend fires this on RUNNING→PAUSE edges (see main._handle_pause_edge).
        // Show a single warning toast with the resolved reason — printer card
        // pip / chip / live counter are driven separately via the printer_status
        // snapshot fields (pause_reason / pause_reason_label / pause_started_at).
        const data = message.data as { filename?: string | null; reason?: string | null } | undefined;
        const printerName = message.printer_name || (message.printer_id !== undefined ? `Printer ${message.printer_id}` : 'Printer');
        const reasonText = data?.reason || t('printers.toast.pauseReasonUnknown', { defaultValue: 'Unknown reason' });
        showToast(t('printers.toast.printPausedEvent', { printer: printerName, reason: reasonText }), 'warning');
        // Refresh printer status so the new pause_* fields land in the UI
        // without waiting for the next polling tick.
        if (message.printer_id !== undefined) {
          debouncedInvalidate(['printerStatus', message.printer_id], 'queue-todo');
        }
        break;
      }

      case 'print_resumed': {
        // PAUSE→RUNNING edge — informational toast, brief and non-warning.
        const data = message.data as { filename?: string | null; paused_for_seconds?: number | null } | undefined;
        const printerName = message.printer_name || (message.printer_id !== undefined ? `Printer ${message.printer_id}` : 'Printer');
        const seconds = data?.paused_for_seconds ?? 0;
        // Format paused_for_seconds → "Nm Ms" / "Mm" / "Ns" client-side rather
        // than reusing the backend's mm:ss to keep the toast short.
        const minutes = Math.floor(seconds / 60);
        const remSec = seconds % 60;
        const pausedFor = minutes > 0
          ? (remSec > 0 ? `${minutes}m ${remSec}s` : `${minutes}m`)
          : `${remSec}s`;
        showToast(t('printers.toast.printResumedEvent', { printer: printerName, duration: pausedFor }), 'success');
        if (message.printer_id !== undefined) {
          debouncedInvalidate(['printerStatus', message.printer_id], 'queue-todo');
        }
        break;
      }

      case 'archive_created':
        debouncedInvalidate('archives');
        debouncedInvalidate('archiveStats');
        invalidateProjectViews();
        break;

      case 'archive_updated':
        debouncedInvalidate('print-state-issues');
        debouncedInvalidate('archives');
        invalidateProjectViews();
        break;

      // Spec part-thumbnails §12.3: a part's picture changed for somebody — a render finished, a
      // choice, a merge, a link. Every view that shows parts gets it; no polling anywhere.
      case 'part_images_changed': {
        // Spec procurement-stock-images R3/R6: a change that is only a picture refreshes the pictures
        // and the product views that carry them — no stock or order figure is read again for it, and
        // no dialog's numbers go stale. Anything else (no flag, or not exactly `true`) is structural.
        const data = (message as { data?: { product_ids?: unknown; images_only?: unknown } }).data;
        if (data?.images_only === true) {
          queuePartImageRefresh(null);
          debouncedInvalidate(...PART_IMAGE_PURE_KEYS);
        } else {
          const ids = data?.product_ids;
          const named =
            Array.isArray(ids) && ids.length > 0 && ids.every((id) => Number.isSafeInteger(id) && id > 0)
              ? (ids as number[])
              : 'all';
          queuePartImageRefresh(named);
          debouncedInvalidate(...PART_IMAGE_VIEW_KEYS);
          invalidateProjectViews();
        }
        break;
      }

      case 'library_file_added':
        debouncedInvalidate('library-files');
        debouncedInvalidate('library-stats');
        // A file landing in a product's folder brings its plates (WS-13 E1 CL4).
        debouncedInvalidate(...PRODUCT_FILE_KEYS);
        break;

      // A scan of an external folder is now a background job, so its progress
      // arrives here rather than in the response to the request that started
      // it. Re-dispatched as a window event because the file-manager page needs
      // the individual numbers — a refetch would say nothing about how far a
      // ten-minute NAS walk has got. Deliberately no query invalidation on
      // progress: the per-file `library_file_added` above already refreshes the
      // list as rows land, and doing it twice per file would refetch the whole
      // library thousands of times during one scan.
      case 'library_scan_progress':
        window.dispatchEvent(new CustomEvent('library-scan-progress', { detail: message }));
        break;

      case 'library_scan_finished':
        window.dispatchEvent(new CustomEvent('library-scan-finished', { detail: message }));
        // Removals and folder changes never emit a per-file event, so this is
        // the only thing that tells the list they happened.
        debouncedInvalidate('library-files');
        debouncedInvalidate('library-folders');
        debouncedInvalidate('library-stats');
        debouncedInvalidate('library-file-card');
        debouncedInvalidate('library-file-plates');
        debouncedInvalidate('library-file-filaments');
        debouncedInvalidate(...PRODUCT_FILE_KEYS);
        break;

      case 'library_file_notes_changed': {
        // gh#3 - notes count changed somewhere; refresh file lists (which
        // carry notes_count) and any open per-file notes query.
        const fileId = (message as unknown as { data?: { file_id?: number } }).data?.file_id;
        debouncedInvalidate('library-files');
        if (typeof fileId === 'number') {
          queryClient.invalidateQueries({ queryKey: ['library-file-notes', fileId] });
        }
        break;
      }

      case 'library_file_details_changed': {
        // A file's link or photos changed somewhere: the lists carry the
        // card's marks, and an open dialog reads the file's own record and
        // its photo list.
        const fileId = (message as unknown as { data?: { file_id?: number } }).data?.file_id;
        debouncedInvalidate('library-files');
        if (typeof fileId === 'number') {
          queryClient.invalidateQueries({ queryKey: ['library-file', fileId] });
          queryClient.invalidateQueries({ queryKey: ['library-file-photos', fileId] });
        }
        break;
      }

      case 'pong':
        // Keepalive response, ignore
        break;

      case 'plate_not_empty':
        // Plate detection found objects - print was paused
        // Dispatch event for toast notification
        window.dispatchEvent(new CustomEvent('plate-not-empty', {
          detail: {
            printer_id: message.printer_id,
            printer_name: (message as unknown as { printer_name?: string }).printer_name,
            message: (message as unknown as { message?: string }).message,
            reason: (message as unknown as { reason?: string }).reason,
          }
        }));
        break;

      case 'spool_assignment_changed':
        // Spool assigned/unassigned/replaced — refresh assignment data across
        // all tabs. ⚠️ BOTH inventory backends send this one event, so all
        // three keys have to go: the internal assignment table AND the two
        // Spoolman queries the printer card reads (its own assign/unassign
        // mutations invalidate exactly these two). With only the internal key
        // here, the Spoolman assign route's broadcast (spec 2026-09-13 §3.3)
        // arrived in the browser and refreshed nothing. The slot rows go at
        // once; the Spoolman spool list is not on the card's path and waits.
        invalidateSlotQueries();
        debouncedInvalidate('spoolman-inventory-spools');
        // What is loaded on the farm changed: the Slice dialog's "only loaded
        // filaments" answer. Refetched only while that query is mounted and
        // enabled — the dialog open with a filter switched on.
        debouncedInvalidate('slicerLoadedFilaments');
        break;

      case 'spool_assignment_verified': {
        // Upstream #2582: the backend read the AMS telemetry back after an
        // assignment and either confirmed the tray accepted it or timed out.
        // Toast the outcome so the AMS→slicer hand-off is no longer silent.
        // Backend always supplies printer_name (falls back to "Printer <id>"),
        // so the '||' here only guards a malformed payload.
        const printer = message.printer_name || 'Printer';
        const slot = message.slot || '?';
        if (message.verified) {
          if (message.kprofile_applied === false) {
            // Filament id landed but the K-profile (cali_idx) did not.
            showToast(
              t('printers.toast.assignmentVerifiedNoKprofile', { slot, printer }),
              'warning'
            );
          } else {
            showToast(t('printers.toast.assignmentVerified', { slot, printer }), 'success');
          }
        } else {
          showToast(t('printers.toast.assignmentNotConfirmed', { slot, printer }), 'warning');
        }
        break;
      }

      case 'spool_auto_assigned':
        // RFID tag matched - refresh inventory and assignment data. The slot
        // row was just rewritten, so it goes at once; the spool list waits.
        debouncedInvalidate('inventory-spools');
        invalidateSlotQueries();
        break;

            case 'stock_spool_config_failed':
              showToast(t('printers.autoStock.configFailed'), 'warning');
              break;
            case 'stock_spool_unavailable':
        showToast(t('printers.autoStock.unavailable'), 'warning');
        break;

      case 'spool_usage_logged':
        // Filament consumption recorded - refresh spool data. The slot hover
        // cards read the spool THROUGH the assignment row (its embedded spool
        // carries the weight), so the assignments queries must refresh too —
        // without them the card showed the pre-print weight until the 30s
        // staleTime lapsed (2026-08-28).
        debouncedInvalidate(
          'inventory-spools',
          'spool-assignments',
          'spoolman-inventory-spools',
          'spoolman-slot-assignments',
          ...forecastQueryKeys,
        );
        break;

      case 'inventory_changed':
        // Spool/location created/updated/deleted/archived/restored - refresh
        // inventory across all tabs plus the storage-location catalog counts.
        debouncedInvalidate(
          'inventory-spools',
          'spoolman-inventory-spools',
          'spool-assignments',
          // A tag linked or unlinked elsewhere (upstream 6c2731a6d): the card's
          // tag → spool map and the link dialog's list.
          'linked-spools',
          'unlinked-spools',
          inventoryLocationsQueryKey,
          ...forecastQueryKeys,
        );
        break;

      case 'macro_executed': {
        // Macro execution result - show toast globally + dispatch for UI state
        const macroData = message.data as Record<string, unknown> | undefined;
        if (macroData) {
          showToast(
            String(macroData.message || 'Macro executed'),
            macroData.success ? 'success' : 'error',
          );
          window.dispatchEvent(new CustomEvent('macro-executed', {
            detail: macroData,
          }));
        }
        break;
      }

      case 'unknown_tag': {
        // Unknown RFID tag detected — dispatch event for UI. The backend
        // ships the slot's current tray data alongside the event so
        // consumers don't have to look it up from the (frequently stale)
        // cached printerStatus query.
        const m = message as unknown as {
          printer_id?: number;
          ams_id?: number;
          tray_id?: number;
          tag_uid?: string;
          tray_uuid?: string;
          tray_type?: string | null;
          tray_color?: string | null;
          tray_sub_brands?: string | null;
          tray_count?: number | null;
          candidate_spool_ids?: number[];
          tray_info_idx?: string | null;
        };
        window.dispatchEvent(new CustomEvent('unknown-tag', {
          detail: {
            printer_id: m.printer_id,
            ams_id: m.ams_id,
            tray_id: m.tray_id,
            tag_uid: m.tag_uid,
            tray_uuid: m.tray_uuid,
            tray_type: m.tray_type,
            tray_color: m.tray_color,
            tray_sub_brands: m.tray_sub_brands,
            tray_count: m.tray_count,
            // Which of several matching spools it is, when the matcher would not choose (upstream #3658).
            tray_info_idx: m.tray_info_idx,
            candidate_spool_ids: m.candidate_spool_ids ?? [],
          }
        }));
        break;
      }

      case 'telegram_chat_registered':
        queryClient.invalidateQueries({ queryKey: ['telegram-chats'] });
        break;

      case 'printer_plates_changed':
        // A swap printer's plate changer count moved: a plate was used, or it was refilled (upstream #3575). The
        // queue page marks a printer whose changer is empty.
        debouncedInvalidate('printers', 'queue-todo', 'queues');
        break;

      case 'background_dispatch':
        window.dispatchEvent(
          new CustomEvent('background-dispatch', {
            detail: (message as unknown as { data?: Record<string, unknown> }).data || {},
          })
        );
        break;

      // Pairing progress goes out as window events rather than only as query
      // invalidation, because the coordinator card needs the individual event
      // ("this device was rejected, and why") and not a refetch. Same shape as
      // background_dispatch above.
      case 'zigbee_device_joining':
      case 'zigbee_device_paired':
      case 'zigbee_device_rejected':
        window.dispatchEvent(new CustomEvent(message.type.replace(/_/g, '-'), { detail: message }));
        queryClient.invalidateQueries({ queryKey: ['zigbee-devices'] });
        break;

      case 'zigbee_device_left':
        queryClient.invalidateQueries({ queryKey: ['zigbee-devices'] });
        // An adopted sensor that just left is still listed -- with its name and
        // place -- and must flip to "not on the network" now, not in 30 s.
        queryClient.invalidateQueries({ queryKey: ['zigbee-sensors'] });
        break;

      case 'sensor_bindings_changed':
        debouncedInvalidate(
          'zigbee-sensors', 'haSensors', 'locationHaSensors',
          'haSensorManagementReadings', 'locationHaSensorManagementReadings',
          'haSensorReadings', 'locationHaSensorReadings', 'locationSensorPrimary',
          inventoryLocationsQueryKey, 'inventory-spools', 'spoolman-inventory-spools',
        );
        break;

      case 'zigbee_status_changed':
        queryClient.invalidateQueries({ queryKey: ['zigbee-status'] });
        // A radio coming up or going down changes every sensor's readings at
        // once, and the section reads them from its own query.
        queryClient.invalidateQueries({ queryKey: ['zigbee-sensors'] });
        // A radio dying mid-session is worth an unprompted message: every plug on
        // it stops answering at once, and nothing else on screen explains why.
        // The reason is shown verbatim — it is the only part that says what to do.
        if (message.state === 'error') {
          showToast(message.reason || t('settings.zigbee.state.error'), 'error');
        }
        break;

      case 'inbox_item':
        // A row landed in this user's inbox (server-side fan-out targets the
        // user, never the farm). The list and the unread counter share the
        // prefix; no toast — the badge is the signal.
        queryClient.invalidateQueries({ queryKey: ['inbox'] });
        break;

    }
  }, [queryClient, debouncedInvalidate, queuePartImageRefresh, invalidateSlotQueries, invalidateProjectViews, throttledPrinterStatusUpdate, showToast, t]);

  // Keep the ref updated with latest handleMessage
  useEffect(() => {
    handleMessageRef.current = handleMessage;
  }, [handleMessage]);

  useEffect(() => queryClient.getQueryCache().subscribe(() => {
    if (invalidationJobsRef.current.size > 0) pumpInvalidationJobs();
  }), [queryClient, pumpInvalidationJobs]);

  useEffect(() => {
    // Defer the initial connect by a microtask so React.StrictMode's
    // mount-unmount-remount dance in dev doesn't create a transient
    // WebSocket that gets closed before its ``onopen`` fires (browsers
    // log a noisy "closed before connection established" warning + then
    // 1006 abnormal-close on that orphan socket). The cleanup below
    // cancels this timer if StrictMode unmounts us before it fires, so
    // only the surviving mount's connect actually runs. In production
    // (no StrictMode) this is a harmless 0 ms delay.
    disposedRef.current = false;
    generationRef.current += 1;
    const ownerPendingInvalidations = pendingInvalidations.current;
    const ownerInvalidationJobs = invalidationJobsRef.current;
    const ownerRunningInvalidations = invalidationRunningRef.current;
    const ownerSatisfiedInvalidations = invalidationSatisfiedRef.current;
    const initTimer = window.setTimeout(connect, 0);

    // Visibility-sync: when the tab returns to the foreground we want
    // (a) fresh data (queries may have been throttled while hidden) and
    // (b) confidence that the WS socket is still alive — browsers can
    // silently kill long-idle sockets without firing onclose.
    //
    // Refresh only mounted farm resources whose own age budget expired (or
    // which were marked dirty while hidden); TanStack still owns stale-only
    // focus refresh for unrelated pages. The existing 10 s
    // pong-timeout watchdog inside connect() handles the "no pong came
    // back" case — if the socket was killed in the background, the
    // watchdog detects it within ~10 s and triggers the standard
    // reconnect path. Healthy sockets just receive a pong and carry on
    // without churning. No more reconnect flicker on every Alt+Tab.
    //
    // The same catch-up runs when a socket opens after a lost connection:
    // the browser fires neither `online` nor a focus when only the server
    // went away and came back, and a read that failed meanwhile would keep
    // its error until its own backed-off poll (the queue's «!» in the sidebar
    // stayed up to 80 s). Then every mounted read that failed is read again,
    // not only the farm keys.
    const resumeReads = () => {
      if (document.visibilityState !== 'visible') return;
      // Spent only with a socket open: a catch-up while the server is still
      // gone would fail again and leave nothing for its comeback.
      const serverBack = serverLostRef.current && wsRef.current?.readyState === WebSocket.OPEN;
      if (serverBack) serverLostRef.current = false;
      // A suspended browser may dispatch visibility before its overdue timers.
      // Consume the existing deadline now; do not restart its firstDirty clock.
      if (pendingInvalidations.current.size > 0) flushDueInvalidations();
      // No blanket active invalidation: that made a quick Alt+Tab refetch
      // perfectly fresh data. Only the mounted farm keys below need our
      // stricter 5/10/15/30-second resume budgets.
      const wsOwnedHashes = new Set([
        ...invalidationJobsRef.current.keys(),
        ...invalidationRunningRef.current.keys(),
      ]);
      for (const dirty of pendingInvalidations.current.values()) {
        for (const query of queryClient.getQueryCache().findAll({ queryKey: dirty.key })) {
          wsOwnedHashes.add(query.queryHash);
        }
      }
      const due: DebouncedQueryKey[] = [];
      for (const query of queryClient.getQueryCache().findAll({ type: 'active' })) {
        // Printer statuses come back with the socket's own bootstrap.
        if (query.queryKey[0] === 'printerStatus'
          || wsOwnedHashes.has(query.queryHash) || query.isDisabled()
          || query.state.fetchStatus !== 'idle') continue;
        const age = farmResumeAgeMs(query.queryKey);
        if (age === null) {
          // Any other read is TanStack's own (stale-on-focus), but for the server's comeback.
          if (serverBack && query.state.error !== null) due.push(query.queryKey);
          continue;
        }
        if (query.state.isInvalidated || query.state.error !== null
          || query.state.dataUpdatedAt === 0
          || Date.now() - query.state.dataUpdatedAt >= age) due.push(query.queryKey);
      }
      if (due.length) debouncedInvalidate(...due);
      pumpInvalidationJobs();
    };
    resumeReadsRef.current = resumeReads;
    const onVisibilityChange = () => {
      if (document.visibilityState !== 'visible') return;
      resumeReads();
      sendPingRef.current?.();
    };
    document.addEventListener('visibilitychange', onVisibilityChange);
    window.addEventListener('online', onVisibilityChange);

    return () => {
      // Mark disposed BEFORE closing so the ws.onclose triggered by close()
      // sees it and won't schedule a post-unmount reconnect.
      disposedRef.current = true;
      generationRef.current += 1;
      resetStatusWork();
      connectingRef.current = false;
      clearTimeout(initTimer);
      document.removeEventListener('visibilitychange', onVisibilityChange);
      window.removeEventListener('online', onVisibilityChange);
      resumeReadsRef.current = null;
      if (reconnectTimeoutRef.current) {
        clearTimeout(reconnectTimeoutRef.current);
      }
      if (invalidationTimeoutRef.current) {
        clearTimeout(invalidationTimeoutRef.current);
      }
      invalidationTimeoutRef.current = null;
      partImageWorkRef.current = null;
      if (invalidationRunnerRef.current !== null) clearTimeout(invalidationRunnerRef.current);
      invalidationRunnerRef.current = null;
      ownerPendingInvalidations.clear();
      ownerInvalidationJobs.clear();
      for (const { query } of ownerRunningInvalidations.values()) {
        void queryClient.cancelQueries({ queryKey: query.queryKey, exact: true });
      }
      ownerRunningInvalidations.clear();
      ownerSatisfiedInvalidations.clear();
      invalidationReadsRef.current = 0;
      if (printerStatusTimeoutRef.current) {
        clearTimeout(printerStatusTimeoutRef.current);
      }
      if (wsRef.current) {
        const socket = wsRef.current;
        wsRef.current = null;
        sendPingRef.current = null;
        socket.close();
      }
    };
  }, [connect, queryClient, flushDueInvalidations, debouncedInvalidate, pumpInvalidationJobs, resetStatusWork]);

  const sendMessage = useCallback((message: Record<string, unknown>) => {
    if (wsRef.current?.readyState === WebSocket.OPEN) {
      wsRef.current.send(JSON.stringify(message));
    }
  }, []);

  return { isConnected, sendMessage };
}
