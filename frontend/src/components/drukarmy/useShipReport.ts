import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';

import type { DrukArmyPhoto, DrukArmyShipment, FulfilmentBody, FulfilmentState } from '../../api/client';
import type { Draft } from '../projects/fulfilment/fulfilmentState';
import { orderBlockQuery } from './orderBlock';
import { useReportDraft } from './useReportDraft';

/** A parcel reported on PrintArmy's site that has no dispatch note here yet. */
export type SiteParcel = Pick<DrukArmyShipment, 'quantity' | 'waybill_there'> & { report_id: number };

const NO_PHOTOS: DrukArmyPhoto[] = [];

/**
 * What a batch of an order's goods tells PrintArmy: the units of the product taken there, with the way they go
 * and their photos – or, with `there`, that they are a parcel reported on the site already. `asked` – the order
 * was made of a request, and this person may issue its goods; nothing is read otherwise.
 */
export function useShipReport({ orderId, asked, state, draft, there }: {
  orderId: number;
  asked: boolean;
  state: FulfilmentState;
  draft: Draft;
  there?: SiteParcel;
}) {
  // A photo taken with a phone a moment ago goes with the batch.
  const query = useQuery({ ...orderBlockQuery(orderId), staleTime: 0, enabled: asked });
  const block = (asked && query.data) || null;
  const shipping = block?.shipping ?? null;
  const units = state.lines
    .filter(({ mode, product_id }) => mode === 'product' && product_id === shipping?.product_id)
    .reduce((sum, { line_id }) => sum + draft[line_id].issue, 0);
  const report = useReportDraft(block?.photos ?? NO_PHOTOS, { method: shipping?.method ?? 'np' });
  // A cancelled take is the person's to say; any other parcel is reported unless they say no.
  const [wanted, setWanted] = useState<boolean | null>(null);
  const can = shipping !== null && shipping.why_not === null && there === undefined;
  const on = can && (wanted ?? !shipping.cancelled);
  const sends = on && units > 0;
  const reading = asked && query.isPending;
  const body: Pick<FulfilmentBody, 'report' | 'report_there'> = there
    ? { report_there: there.report_id }
    : sends ? { report: report.body } : {};
  return {
    block,
    shipping,
    units,
    can,
    on,
    setWanted,
    report,
    there,
    reading,
    /** Why the block could not be read, with nothing known of it from before. */
    failed: asked && query.isError && query.data === undefined ? (query.error as Error) : null,
    readAgain: () => {
      if (asked) void query.refetch();
    },
    /** Nothing here holds the batch back. */
    ready: !reading && (there ? units === there.quantity : !sends || report.ready),
    body,
  };
}

export type ShipReport = ReturnType<typeof useShipReport>;
