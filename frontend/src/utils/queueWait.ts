import type { TFunction } from 'i18next';

export type WaitingItem = {
  waiting_reason: string | null;
  waiting_reason_code?: string | null;
  printer_id?: number | null;
};

/** The waits whose text the frontend owns; every other one is the backend's own sentence. */
const TRANSLATED_WAITS = new Set(['dispatch_runtime_conflict', 'maintenance', 'plate_changer_empty', 'reading_spools']);

export function queueWaitText(item: WaitingItem, t: TFunction): string | null {
  const code = item.waiting_reason_code;
  return code && TRANSLATED_WAITS.has(code) ? t(`monitor.waits.${code}`) : item.waiting_reason;
}
