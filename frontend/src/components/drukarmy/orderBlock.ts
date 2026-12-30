import type { QueryClient } from '@tanstack/react-query';

import { api, type DrukArmyOrder } from '../../api/client';

const queryKey = (orderId: number) => ['drukarmyOrder', orderId] as const;

/** What an order knows of its PrintArmy request: one entry for the order's page and the windows over it. */
export const orderBlockQuery = (orderId: number) => ({
  queryKey: queryKey(orderId),
  queryFn: () => api.drukarmyOrder(orderId),
});

/** An answer that carries the block: a reading that started before it does not come over it. */
export async function keepOrderBlock(queryClient: QueryClient, orderId: number, answer: DrukArmyOrder | null) {
  await queryClient.cancelQueries({ queryKey: queryKey(orderId) });
  queryClient.setQueryData(queryKey(orderId), answer);
}
