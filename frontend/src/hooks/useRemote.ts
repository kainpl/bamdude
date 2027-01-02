import { useContext } from 'react';
import type { RemoteView } from '../api/client';
import { AuthContext } from '../contexts/AuthContext';

/**
 * What is left of a signed-in person's work from afar and until when; `null` at home.
 *
 * Whether the page was opened from afar at all, signed in or not, is `useFromAfar`'s.
 */
export function useRemote(): RemoteView | null {
  return useContext(AuthContext)?.user?.remote ?? null;
}
