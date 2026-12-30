import { useEffect, useId, useRef, useState, type ReactNode } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api } from '../../../api/client';
import type { CancelPreview, DrukArmyOrder } from '../../../api/client';
import { useAuth } from '../../../contexts/AuthContext';
import { useToast } from '../../../contexts/ToastContext';
import { invalidateDrukarmyTakes, invalidateOrderViews } from '../../../utils/queryInvalidation';
import { Button } from '../../Button';
import { orderBlockQuery } from '../../drukarmy/orderBlock';
import { unitsOnTheWay } from '../../drukarmy/parcels';
import { WorkshopDialog } from '../../workshop/WorkshopDialog';
import type { OrderRef } from './orderRef';

/** How many parts are named; one more is named too, for «and 1 more» would say no less. */
const NAMED = 10;

/** PrintArmy takes nothing back of these. */
const OVER = ['fulfilled', 'cancelled'];

/**
 * Cancelling an order (WS-13 E6 B05; spec drukarmy-shipping, §6): what the order printed and did not
 * receive goes to the free stock with it, unless the person takes the tick off. The parts and their
 * counts are the server's (`cancel-preview`), read when the dialog opens – and it recounts them when
 * the order is cancelled. Prints no line counts are not part of it: they stay, and the dialog says so.
 *
 * An order made of a PrintArmy request gives that back as well, unless the person takes that tick off or
 * is not the one who took it. That goes first: PrintArmy refused – the order is as it was, and the tick
 * can be taken off.
 *
 * ⚠️ The choice never stands in the way of the cancel: where the parts or the request cannot be read, or
 * the person may not move stock, the order is cancelled without giving, and the dialog says so before.
 */
export function CancelOrderDialog({ order, onClose }: { order: OrderRef; onClose: () => void }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { hasPermission } = useAuth();
  const { showToast } = useToast();
  // «One click, one request» holds by the ref: `isPending` is still false in the same tick (E6 I4.6).
  const sent = useRef(false);
  const primaryId = useId();
  const [keeps, setKeeps] = useState(false);
  const [keepsTake, setKeepsTake] = useState(false);

  const preview = useQuery({
    queryKey: ['order-cancel-preview', order.id],
    queryFn: () => api.getOrderCancelPreview(order.id),
    staleTime: 0,
    gcTime: 0, // never the count of an earlier opening
  });
  const printed = preview.data != null && preview.data.parts.length > 0;
  const gives = printed && preview.data.can_move && !keeps;

  const ofRequest = order.drukarmy_request_id != null;
  const request = useQuery({ ...orderBlockQuery(order.id), staleTime: 0, enabled: ofRequest });
  const block = (ofRequest && request.data) || null;
  const mayRefuse = block !== null && block.mine && block.take.connected && hasPermission('drukarmy:auth');
  const refuses = mayRefuse && !OVER.includes(block.take.state) && !keepsTake;

  const cancel = useMutation({
    mutationFn: async () => {
      if (refuses) await api.drukarmyRefuse(block.take.take_id);
      return api.updateOrder(order.id, { status: 'cancelled', prints_to_stock: gives });
    },
    onSuccess: () => {
      invalidateOrderViews(queryClient, { orderId: order.id });
      if (ofRequest) invalidateDrukarmyTakes(queryClient);
      showToast(t('orders.toast.cancelled'));
      onClose();
    },
    onError: () => {
      sent.current = false;
      void preview.refetch(); // refused – what is printed may have moved
      if (ofRequest) void request.refetch(); // and the request may be given back already
    },
  });

  // A refusal leaves focus on the button that sent it — never on BODY (C08, for every dialog).
  useEffect(() => {
    if (cancel.isError) document.getElementById(primaryId)?.focus();
  }, [cancel.isError, cancel.error, primaryId]);

  return (
    <WorkshopDialog
      size="sm"
      onClose={onClose}
      title={t('orders.confirm.cancelTitle')}
      subtitle={`${order.code} · ${order.name}`}
      pending={cancel.isPending}
      error={cancel.isError ? (cancel.error as Error).message : undefined}
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={cancel.isPending}>
            {t('orders.confirm.cancelNo')}
          </Button>
          <Button
            id={primaryId}
            variant="danger"
            disabled={cancel.isPending || preview.isPending || (ofRequest && request.isPending)}
            onClick={() => {
              if (sent.current) return;
              sent.current = true;
              cancel.mutate();
            }}
          >
            {t('orders.confirm.cancelYes')}
            {cancel.isPending && '…'}
          </Button>
        </>
      }
    >
      <div className="space-y-3 text-sm text-bambu-gray-light">
        <p>{t('orders.confirm.cancelBody')}</p>
        {block !== null ? (
          !OVER.includes(block.take.state) && (
            <GiveBack
              block={block}
              mayRefuse={mayRefuse}
              checked={refuses}
              disabled={cancel.isPending}
              onChange={(give) => setKeepsTake(!give)}
            />
          )
        ) : ofRequest && request.isError ? (
          <div role="alert" className="space-y-2 text-red-600 dark:text-red-500">
            <p>{t('orders.confirm.cancelDrukarmy')}</p>
            <Button
              variant="secondary"
              size="sm"
              disabled={request.isFetching || cancel.isPending}
              onClick={() => void request.refetch()}
            >
              {t('common.retry')}
            </Button>
          </div>
        ) : (
          ofRequest && request.isPending && <Reading />
        )}
        {preview.data != null ? (
          <>
            {printed && (
              <GivePrinted
                preview={preview.data}
                checked={gives}
                disabled={cancel.isPending}
                onChange={(give) => setKeeps(!give)}
              />
            )}
            {preview.data.uncounted_prints > 0 && (
              <p>{t('orders.confirm.cancelUncounted', { count: preview.data.uncounted_prints })}</p>
            )}
          </>
        ) : preview.isError ? (
          <div role="alert" className="space-y-2 text-red-600 dark:text-red-500">
            <p>{t('orders.confirm.cancelGiveFailed')}</p>
            <Button
              variant="secondary"
              size="sm"
              disabled={preview.isFetching || cancel.isPending}
              onClick={() => void preview.refetch()}
            >
              {t('common.retry')}
            </Button>
          </div>
        ) : (
          <Reading />
        )}
      </div>
    </WorkshopDialog>
  );
}

function Reading() {
  const { t } = useTranslation();
  return (
    <div role="status" aria-busy className="h-10 rounded-lg bg-bambu-dark-tertiary/60 animate-pulse">
      <span className="sr-only">{t('common.loading')}</span>
    </div>
  );
}

function GiveBack({
  block,
  mayRefuse,
  ...box
}: {
  block: DrukArmyOrder;
  mayRefuse: boolean;
  checked: boolean;
  disabled: boolean;
  onChange: (give: boolean) => void;
}) {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const { take, mine, taken_by: takenBy } = block;
  const onTheWay = unitsOnTheWay(block.shipments);
  const left = Math.max(0, take.reserved - take.shipped - onTheWay);
  const words = !mayRefuse
    ? !mine
      ? takenBy ? t('orders.confirm.cancelRefuseOther', { name: takenBy }) : t('orders.confirm.cancelRefuseNobody')
      : t(hasPermission('drukarmy:auth') ? 'orders.confirm.cancelRefuseConnect' : 'orders.confirm.cancelRefuseNoRight')
    : !box.checked
      ? t('orders.confirm.cancelRefuseNot')
      : [
          t('orders.confirm.cancelRefuseBody', { left }),
          onTheWay > 0 && t('drukarmyTake.refuseOnTheWay', { count: onTheWay }),
        ].filter(Boolean).join(' ');
  return <Choice {...box} disabled={box.disabled || !mayRefuse} label={t('orders.confirm.cancelRefuse')}>{words}</Choice>;
}

function GivePrinted({
  preview,
  checked,
  disabled,
  onChange,
}: {
  preview: CancelPreview;
  checked: boolean;
  disabled: boolean;
  onChange: (give: boolean) => void;
}) {
  const { t } = useTranslation();
  const named = preview.parts.length > NAMED + 1 ? preview.parts.slice(0, NAMED) : preview.parts;
  const more = preview.parts.length - named.length;
  const parts = named.map((part) => `${part.name} ×${part.count}`);
  if (more > 0) parts.push(t('orders.confirm.cancelGiveMore', { more }));
  return (
    <Choice label={t('orders.confirm.cancelGive')} checked={checked} disabled={disabled || !preview.can_move} onChange={onChange}>
      <span className="block break-words">{parts.join(' · ')}</span>
      {!preview.can_move && <span className="mt-1 block">{t('orders.confirm.cancelGiveNoRight')}</span>}
    </Choice>
  );
}

/** A box with what comes of it under its name. */
function Choice({
  label,
  checked,
  disabled,
  onChange,
  children,
}: {
  label: string;
  checked: boolean;
  disabled: boolean;
  onChange: (on: boolean) => void;
  children: ReactNode;
}) {
  const labelId = useId();
  const helpId = useId();
  return (
    <label className="flex items-start gap-3">
      <input
        type="checkbox"
        className="mt-1 h-4 w-4 shrink-0 accent-bambu-green"
        aria-labelledby={labelId}
        aria-describedby={helpId}
        checked={checked}
        disabled={disabled}
        onChange={(event) => onChange(event.target.checked)}
      />
      <span className="min-w-0">
        <span id={labelId} className="text-white">
          {label}
        </span>
        <span id={helpId} className="mt-0.5 block text-xs text-bambu-gray">
          {children}
        </span>
      </span>
    </label>
  );
}
