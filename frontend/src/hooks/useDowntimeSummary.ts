import { useQuery } from '@tanstack/react-query';
import { api } from '../api/client';
import type { DowntimeSummary } from '../api/client';

/**
 * The downtime journal's sidebar count («Extended maintenance»): records open now and closed
 * ones still without a cause, in the caller's printer scope. Keyed under `['downtime']`, so every
 * journal mutation refreshes it; the one-minute poll catches what triggers and other people
 * changed. Asked only while the farm keeps the journal and the caller may read it.
 */
export function useDowntimeSummary(enabled: boolean) {
  return useQuery<DowntimeSummary>({
    queryKey: ['downtime', 'summary'],
    queryFn: () => api.getDowntimeSummary(),
    enabled,
    staleTime: 30_000,
    refetchInterval: 60_000,
  });
}
