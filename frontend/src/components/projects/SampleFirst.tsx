import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { AlertTriangle } from 'lucide-react';

import type { DrukArmySampleKit, Order } from '../../api/client';
import { Button } from '../Button';
import { orderBlockQuery, sampleKitQuery } from '../drukarmy/orderBlock';

/**
 * While PrintArmy waits for the quality check of the order's take, the plan says that the whole batch is too early,
 * and offers one kit when the turn is the maker's. Nothing is forbidden, and an order without a check asks nothing.
 */
export function SampleFirst({ order, lineId, onOneKit, disabled }: {
  order: Order;
  /** Only this line is being sent: one of another product has nothing to do with the check. */
  lineId?: number;
  /** Leaves the plan with one kit; absent for who may not change it. */
  onOneKit?: (kit: DrukArmySampleKit) => void;
  disabled: boolean;
}) {
  const { t } = useTranslation();
  // The block above the plan reads it again and again; the plan itself does not.
  const { data: block } = useQuery({ ...orderBlockQuery(order.id), enabled: order.drukarmy_request_id != null, staleTime: 30_000 });
  const state = block?.check?.state;
  const first = state === 'needed' || state === 'rejected';
  const { data: kit } = useQuery({ ...sampleKitQuery(order.id), enabled: first && onOneKit !== undefined, staleTime: 30_000 });
  if (!first && state !== 'going' && state !== 'curator') return null;
  const productOf = (id?: number | null) => order.lines.find((line) => line.id === id)?.product_id;
  if (lineId !== undefined && productOf(lineId) !== productOf(block?.line_id)) return null;
  // What is queued or printing is the test print already; a part that is not sliced the plan names itself.
  const offered = first && kit && !kit.busy && kit.rows.length > 0;
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-xl border border-amber-500/40 bg-amber-500/10 px-4 py-3 text-sm">
      <AlertTriangle className="h-4 w-4 shrink-0 text-amber-700 dark:text-amber-400" />
      <p className="min-w-0 flex-1 basis-60 text-amber-800 dark:text-amber-200">
        {t(`drukarmyCheck.plan.${first ? 'first' : state}`)}
      </p>
      {offered && onOneKit && (
        <Button size="sm" variant="secondary" disabled={disabled} onClick={() => onOneKit(kit)}>{t('drukarmyCheck.plan.oneKit')}</Button>
      )}
    </div>
  );
}
