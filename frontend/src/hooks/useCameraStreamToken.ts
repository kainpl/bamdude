import { useEffect, useRef } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  api,
  getMediaToken,
  getStreamToken,
  isCameraMediaPath,
  setMediaToken,
  setStreamToken,
} from '../api/client';
import { useAuth } from '../contexts/AuthContext';
import { isOwnedCameraImage } from './useCameraImageRef';

/** `src` with its `token=` replaced by (or given) *token*. */
function stampToken(src: string, token: string): string {
  const withoutToken = src.replace(/([?&])token=[^&]*(&|$)/, (_m, pre, post) =>
    post === '&' ? pre : pre === '?' ? '' : ''
  );
  const sep = withoutToken.includes('?') ? '&' : '?';
  return `${withoutToken}${sep}token=${encodeURIComponent(token)}`;
}

/**
 * Walks the DOM and updates every <img>/<video> pointing at /api/v1/ so its
 * src carries the current token. Exported for unit testing; called from
 * useStreamTokenSync when a token arrives after first render.
 *
 * *applies* narrows it to the sources that take THIS token: the camera routes
 * take the camera token and every other picture the media token, and neither
 * accepts the other (audit D9 a2).
 *
 * An image whose address `useCameraImageRef` writes — a live stream — is left
 * to it: its owner re-renders on the new token and re-opens the stream once.
 * Stamped here as well, the stream was restarted twice per refresh.
 *
 * A picture that has already loaded keeps the address it loaded with: it is on the screen, and
 * a new address (the token is part of it) made the browser download it again — every picture
 * of the page at once, after each refresh.
 */
export function rewriteMediaSrcWithToken(
  root: ParentNode,
  token: string,
  applies: (src: string) => boolean = () => true
): number {
  const tokenParam = `token=${encodeURIComponent(token)}`;
  let updated = 0;
  root
    .querySelectorAll<HTMLImageElement | HTMLVideoElement>(
      'img[src*="/api/v1/"], video[src*="/api/v1/"]'
    )
    .forEach((el) => {
      const src = el.getAttribute('src') || '';
      if (src.includes(tokenParam) || !applies(src) || isOwnedCameraImage(el)) return;
      if (el instanceof HTMLImageElement && el.complete && el.naturalWidth > 0) return;
      el.src = stampToken(src, token);
      updated += 1;
    });
  return updated;
}

const isMediaPath = (src: string) => !isCameraMediaPath(src);

/**
 * Whether the load error now being dispatched on *el* was answered by `useStreamTokenSync`
 * with a retry into this same element (WS-13 E8-V01). Its listener runs first — in the
 * capture phase on the document — so by the time the element's own `onError` reads `src`,
 * that is already the retry's address, not the one that failed. A component that swaps a
 * failed picture for a placeholder asks this first, and keeps the element on the page
 * either way: a token refresh rewrites every `<img>` still there.
 */
export function mediaRetryStarted(el: HTMLImageElement | HTMLVideoElement): boolean {
  const retried = el.dataset.mediaRetry;
  return retried != null && retried === el.getAttribute('src');
}

// Tokens last 60 minutes; refresh a little before.
const TOKEN_REFRESH_MS = 50 * 60 * 1000;

/**
 * How long a picture that failed WITH the current token waits before it is asked again, attempt by
 * attempt — each with up to half as much again at random, so a page's failures do not come back
 * together. Such a failure is most often a busy server (a 503 when a page of hundreds of thumbnails
 * meets a small box), not a lost token. After the last attempt the failure is its component's.
 */
export const MEDIA_RETRY_DELAYS_MS = [2_000, 5_000, 15_000];

/** At most one question to the server per window about whether the media token still holds. */
const TOKEN_PROBE_WINDOW_MS = 5_000;

/** Whether the server refuses the token *src* carries (a 401): only that is worth a new token. */
async function tokenRefused(src: string): Promise<boolean> {
  try {
    const response = await fetch(src, { cache: 'no-store', credentials: 'same-origin' });
    response.body?.cancel().catch(() => {});
    return response.status === 401;
  } catch {
    return false;
  }
}

/**
 * Fetches and caches the two URL tokens for <img>/<video> src URLs and stores
 * them globally (setStreamToken / setMediaToken) so URL generators in client.ts
 * can use withStreamToken() / withMediaToken() automatically.
 *
 * - The MEDIA token — thumbnails, plates, covers, timelapses — for every
 *   signed-in user (audit D9 a2). What it reaches is the server's decision,
 *   per resource.
 * - The CAMERA token only for a user who may view the camera: asking without
 *   `camera:view` was a 403 on every page load for everyone else.
 *
 * Also listens for image/video load errors on token-protected URLs: a picture
 * that failed with the current token is asked again later (`MEDIA_RETRY_DELAYS_MS`)
 * and the media token is refreshed only when the server refuses it (a backend
 * restart can drop tokens); a camera failure with the current token refreshes
 * the camera token. A picture that rendered WITHOUT its token — a URL the server
 * handed over and nobody wrapped — is stamped once, so it recovers instead of
 * staying broken.
 *
 * Mount this hook once near the app root (e.g., in App.tsx or a layout component).
 */
export function useStreamTokenSync() {
  const { user, hasPermission } = useAuth();
  const queryClient = useQueryClient();
  const refreshingRef = useRef(false);
  const probingRef = useRef(false);
  const canViewCamera = !!user && hasPermission('camera:view');

  // Key the tokens by user id so a login/logout invalidates the cache
  // automatically — otherwise a failed anonymous fetch on the login page
  // would be cached and never retried after sign-in (upstream 32c0b169).
  const { data: streamData } = useQuery({
    queryKey: ['camera-stream-token', user?.id ?? null],
    queryFn: () => api.getCameraStreamToken(),
    enabled: canViewCamera,
    staleTime: TOKEN_REFRESH_MS,
    refetchInterval: TOKEN_REFRESH_MS,
  });
  const { data: mediaData } = useQuery({
    queryKey: ['media-token', user?.id ?? null],
    queryFn: () => api.getMediaToken(),
    enabled: !!user,
    staleTime: TOKEN_REFRESH_MS,
    refetchInterval: TOKEN_REFRESH_MS,
  });

  useEffect(() => {
    const newToken = streamData?.token ?? null;
    setStreamToken(newToken);
    // Images/videos that rendered before the token arrived have src URLs
    // without ?token=…; update them in place so they reload with auth.
    if (newToken) {
      rewriteMediaSrcWithToken(document, newToken, isCameraMediaPath);
    }
    return () => setStreamToken(null);
  }, [streamData?.token]);

  useEffect(() => {
    const newToken = mediaData?.token ?? null;
    setMediaToken(newToken);
    if (newToken) {
      rewriteMediaSrcWithToken(document, newToken, isMediaPath);
    }
    return () => setMediaToken(null);
  }, [mediaData?.token]);

  useEffect(() => {
    if (!user) return;

    const retries = new Map<HTMLImageElement | HTMLVideoElement, ReturnType<typeof setTimeout>>();
    const scheduleRetry = (el: HTMLImageElement | HTMLVideoElement, src: string) => {
      const attempt = el.dataset.mediaAttemptsFor === src ? Number(el.dataset.mediaAttempts ?? 0) : 0;
      if (attempt >= MEDIA_RETRY_DELAYS_MS.length) return; // given up: the failure is its component's
      el.dataset.mediaAttemptsFor = src;
      el.dataset.mediaAttempts = String(attempt + 1);
      el.dataset.mediaRetry = src;
      clearTimeout(retries.get(el));
      const delay = MEDIA_RETRY_DELAYS_MS[attempt] * (1 + Math.random() / 2);
      retries.set(
        el,
        setTimeout(() => {
          retries.delete(el);
          // A page that closed, or a picture that moved on (a new token, a new version), is not asked again.
          if (el.isConnected && el.getAttribute('src') === src) el.src = src;
        }, delay),
      );
    };

    const handleError = (event: Event) => {
      const el = event.target;
      if (!(el instanceof HTMLImageElement || el instanceof HTMLVideoElement)) return;
      // The mark answers for ONE failure — this one, until it sets it again below.
      delete el.dataset.mediaRetry;

      const src = el.getAttribute('src') || '';
      if (!src.includes('/api/v1/')) return;
      const camera = isCameraMediaPath(src);
      const token = camera ? getStreamToken() : getMediaToken();
      if (!token) return;

      if (!src.includes(`token=${encodeURIComponent(token)}`)) {
        // Rendered without its token, or with the other one. Stamp it — once
        // per token, so a picture that fails for another reason cannot loop.
        // (A live stream's image has ONE writer, its owner, which follows the
        // token by itself.)
        if (isOwnedCameraImage(el)) return;
        if (el.dataset.tokenStamped === token) return;
        el.dataset.tokenStamped = token;
        el.src = stampToken(src, token);
        el.dataset.mediaRetry = el.getAttribute('src') ?? '';
        return;
      }

      if (camera) {
        // It carried the current token and still failed: the token may have
        // been dropped (backend restart). Refresh it, at most every 5 seconds.
        if (refreshingRef.current) return;
        refreshingRef.current = true;
        queryClient.invalidateQueries({ queryKey: ['camera-stream-token'] });
        setTimeout(() => {
          refreshingRef.current = false;
        }, 5000);
        return;
      }

      // A picture that failed with the current token: most often a busy server, not a lost token.
      // It is asked again later, into the same element; and the server is asked — once per window,
      // for the whole page — whether the token still holds. Only a refusal refreshes it: a refresh
      // rewrites every picture still loading, and done for every failure on a busy server it was a
      // new burst of the whole page every five seconds.
      scheduleRetry(el, src);
      if (probingRef.current) return;
      probingRef.current = true;
      setTimeout(() => {
        probingRef.current = false;
      }, TOKEN_PROBE_WINDOW_MS);
      void tokenRefused(src).then((refused) => {
        if (refused) queryClient.invalidateQueries({ queryKey: ['media-token'] });
      });
    };

    document.addEventListener('error', handleError, true);
    return () => {
      document.removeEventListener('error', handleError, true);
      retries.forEach((timer) => clearTimeout(timer));
      retries.clear();
    };
  }, [user, queryClient]);
}
