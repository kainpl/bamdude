import type { QueryClient } from '@tanstack/react-query';

import { api, type DrukArmyCheck, type DrukArmyOrder, type DrukArmyPhoto } from '../../api/client';

const queryKey = (orderId: number) => ['drukarmyOrder', orderId] as const;

/** What an order knows of its PrintArmy request: one entry for the order's page and the windows over it. */
export const orderBlockQuery = (orderId: number) => ({
  queryKey: queryKey(orderId),
  queryFn: () => api.drukarmyOrder(orderId),
});

/** One kit of what the take is of, as the order's plan would print it: for the window of a test print and the plan. */
export const sampleKitQuery = (orderId: number) => ({
  queryKey: ['drukarmySampleKit', orderId] as const,
  queryFn: () => api.drukarmySampleKit(orderId),
});

/** An answer that carries the block: a reading that started before it does not come over it. */
export async function keepOrderBlock(queryClient: QueryClient, orderId: number, answer: DrukArmyOrder | null) {
  await queryClient.cancelQueries({ queryKey: queryKey(orderId) });
  queryClient.setQueryData(queryKey(orderId), answer);
}

/** A file that has just come stands in the block at once, whatever a reading started before it says. */
export const keepPhoto = (queryClient: QueryClient, orderId: number, photo: DrukArmyPhoto) =>
  queryClient.setQueryData<DrukArmyOrder | null>(
    queryKey(orderId),
    (kept) => kept && { ...kept, photos: [...kept.photos.filter(({ id }) => id !== photo.id), photo] },
  );

/** Whether PrintArmy still waits for the quality check of the order's take. */
export const isBeingChecked = (check: DrukArmyCheck | null): check is DrukArmyCheck =>
  check !== null && check.state !== 'accepted' && check.state !== 'over';
