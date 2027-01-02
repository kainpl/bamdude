/**
 * Whether this page was opened from afar, through BamDude Cloud, and not at home. The farm says so in
 * `/auth/status`, before anybody signs in (`AuthContext`). Kept here and not in the context: the code that sends
 * requests asks it too.
 */
import { useSyncExternalStore } from 'react';

/** From afar a camera shows pictures this often, and never live video. The farm keeps one picture for five
 *  seconds (`_SNAPSHOT_CACHE_TTL_SECONDS`): asked sooner, it gives the same one again. */
export const REMOTE_PICTURE_MS = 6000;

let fromAfar = false;
const listeners = new Set<() => void>();

export function setFromAfar(next: boolean): void {
  if (next === fromAfar) return;
  fromAfar = next;
  listeners.forEach((listener) => listener());
}

export const isFromAfar = (): boolean => fromAfar;

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export const useFromAfar = (): boolean => useSyncExternalStore(subscribe, isFromAfar);
