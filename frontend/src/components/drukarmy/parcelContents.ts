import type { DrukArmyOrder, DrukArmyRecipient } from '../../api/client';

/** The two headings on the PrintArmy sticker, joined for a single carrier field.
 * Use the count of this dispatch only. A mixed dispatch needs a manual description. */
export function parcelContents(
  requestId: number | null | undefined,
  block: Pick<DrukArmyOrder, 'request_id' | 'shipping'> | null,
  matched: number,
  total: number,
  live?: Pick<DrukArmyRecipient, 'request_id' | 'product_code'> | null,
) {
  const local = block?.shipping?.product_code?.trim();
  const fresh = live?.product_code?.trim();
  if (fresh && (live?.request_id !== requestId || (local && local !== fresh))) return '';
  const code = fresh || local;
  if (!code || !requestId || block?.request_id !== requestId || !block.shipping?.product_id ||
      matched !== total || !Number.isSafeInteger(total) || total <= 0 || /[\r\n]/.test(code)) return '';
  const text = `Пластик ${requestId} ${code} ${total}шт`;
  return text.length <= 100 ? text : '';
}
