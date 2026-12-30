import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';

import { api, type ApiError, type DrukArmyRecipient, type FulfilmentRecipient } from '../../api/client';

const FIELDS = ['name', 'phone', 'delivery_method', 'delivery_details'] as const;

/**
 * Who the parcel goes to, read at PrintArmy each time the window opens and forgotten when it closes. After a
 * restore (`held`) BamDude asks PrintArmy nothing by itself: then it is read by a press.
 */
export function useTheirRecipient(orderId: number, { asked, held }: { asked: boolean; held: boolean }) {
  const [pressed, setPressed] = useState(false);
  const query = useQuery({
    queryKey: ['drukarmyRecipient', orderId, pressed],
    queryFn: () => api.drukarmyRecipient(orderId, pressed),
    enabled: asked && (!held || pressed),
    // An answer over what is being typed would be no help.
    staleTime: Infinity,
    gcTime: 0,
    retry: false,
  });
  return {
    found: query.data,
    reading: query.isFetching,
    error: query.isFetching ? null : (query.error as ApiError | null),
    /** Nobody has read it yet, and only a press does. */
    waits: asked && held && !pressed,
    read: () => (held && !pressed ? setPressed(true) : void query.refetch()),
  };
}

export type TheirRecipient = ReturnType<typeof useTheirRecipient>;

/** The recipient with PrintArmy's word in every field that is still as it was when the window opened. What
 *  PrintArmy does not say stays empty: whoever the order's customer has is somebody else. */
export function withTheirs(now: FulfilmentRecipient, opened: FulfilmentRecipient, theirs: DrukArmyRecipient): FulfilmentRecipient {
  const next = { ...now };
  for (const field of FIELDS) {
    if ((now[field] ?? '') === (opened[field] ?? '')) next[field] = theirs[field];
  }
  return { ...next, contact_id: next.name === now.name && next.phone === now.phone ? now.contact_id : null };
}
