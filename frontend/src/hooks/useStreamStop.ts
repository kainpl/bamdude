import { useCallback, useEffect, useRef } from 'react';
import { getAuthToken } from '../api/client';
import { stopPath, type CameraSource } from '../utils/cameraSource';

// A re-opened stream has a new id; a view re-opens a handful of times before it closes.
const REMEMBERED_STREAMS = 16;

/**
 * Tells the server that this view has stopped watching, and which streams it opened.
 *
 * Safari keeps the connection of an MJPEG `<img>` open after the element is gone, whatever the page does
 * to it, so the server ends those streams itself (upstream #4002). It is given every id the view used, not
 * only the last: each re-opened stream has its own, and the ones before it may still be held. `keepalive`,
 * because the request usually leaves while the view is being taken down.
 */
export function useStreamStop(source: CameraSource, viewerId: string, streaming: boolean): () => void {
  const opened = useRef<string[]>([]);
  useEffect(() => {
    if (!streaming || opened.current.includes(viewerId)) return;
    opened.current = [...opened.current, viewerId].slice(-REMEMBERED_STREAMS);
  }, [viewerId, streaming]);

  const { kind, id } = source;
  return useCallback(() => {
    const headers: Record<string, string> = {};
    const token = getAuthToken();
    if (token) headers['Authorization'] = `Bearer ${token}`;
    fetch(stopPath({ kind, id }, opened.current), { method: 'POST', keepalive: true, headers }).catch(() => {});
  }, [kind, id]);
}
