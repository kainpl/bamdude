import { useQuery } from '@tanstack/react-query';
import { api } from '../api/client';
import type { SparePartStockSummary } from '../api/client';

/**
 * The spare-parts stock's sidebar count («Extended maintenance»): the items below their minimum,
 * with the stock's value and the used parts in it for the stock tab. Keyed under
 * `['spare-parts']`, so every stock mutation refreshes it; the one-minute poll catches what
 * other people changed. Asked only while the farm keeps the journal and the caller may read the stock.
 */
export function useSparePartsSummary(enabled: boolean) {
  return useQuery<SparePartStockSummary>({
    queryKey: ['spare-parts', 'summary'],
    queryFn: () => api.getSparePartStockSummary(),
    enabled,
    staleTime: 30_000,
    refetchInterval: 60_000,
  });
}
