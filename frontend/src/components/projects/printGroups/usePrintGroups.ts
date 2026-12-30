import { useQuery } from '@tanstack/react-query';

import { api } from '../../../api/client';

/** What of an order can be printed as one project, and what of it is made already: one read for the plan, the
 *  DrukArmy block and the open window. `enabled: false` only looks at what the others read. */
export function usePrintGroups(orderId: number, { enabled }: { enabled: boolean }) {
  return useQuery({
    queryKey: ['order-print-groups', orderId],
    queryFn: () => api.getOrderPrintGroups(orderId),
    enabled,
  });
}
