import type { TFunction } from 'i18next';
import type { StaggerGroup, StaggerState } from '../api/client';

export type WaitingItem = {
  waiting_reason: string | null;
  waiting_reason_code?: string | null;
  printer_id?: number | null;
};

/** The waits whose text the frontend owns; every other one is the backend's own sentence. */
const TRANSLATED_WAITS = new Set([
  'dispatch_runtime_conflict', 'maintenance', 'plate_changer_empty', 'no_card_no_internal', 'card_unusable', 'reading_spools', 'stagger',
]);

const NAMES_SHOWN = 3;

function names(printers: { printer_name: string }[]): string {
  const more = printers.length - NAMES_SHOWN;
  return printers.slice(0, NAMES_SHOWN).map((p) => p.printer_name).join(', ') + (more > 0 ? ` +${more}` : '');
}

/**
 * Why this printer still waits for its staggered start: in each group without room for it, who heats
 * there and who has waited longer. Only what the state shows this reader -- a group whose printers they
 * may not see is named alone. Null when the state does not know the printer as waiting.
 */
export function staggerWaitText(state: StaggerState | undefined, printerId: number | null | undefined, t: TFunction): string | null {
  const standing = (state?.groups ?? []).flatMap((group) => {
    const own = group.waiting?.find((w) => w.printer_id === printerId);
    if (!own) return [];
    const heating = group.slots.filter((s) => s.printer_id !== printerId);
    const ahead = group.waiting.filter((w) => w.order < own.order && !heating.some((s) => s.printer_id === w.printer_id));
    const held = group.occupied + ahead.reduce((sum, w) => sum + w.load, 0);
    return [{ group, heating, ahead, full: held + own.load > group.cap }];
  });
  if (!standing.length) return null;
  const full = standing.filter((s) => s.full);
  const text = (group: StaggerGroup, parts: string[]) => {
    const why = parts.join('; ') || t('queue.stagger.waitRoom');
    return group.label ? t('queue.stagger.waitIn', { group: group.label, why }) : t('queue.stagger.wait', { why });
  };
  return (full.length ? full : standing).map(({ group, heating, ahead }) => text(group, [
    ...(heating.length ? [t('queue.stagger.waitHeating', { list: names(heating) })] : []),
    ...(ahead.length ? [t('queue.stagger.waitAhead', { list: names(ahead) })] : []),
  ])).join(' · ');
}

export function queueWaitText(item: WaitingItem, t: TFunction, stagger?: StaggerState): string | null {
  const code = item.waiting_reason_code;
  if (code === 'stagger') return staggerWaitText(stagger, item.printer_id, t) ?? t('monitor.waits.stagger');
  return code && TRANSLATED_WAITS.has(code) ? t(`monitor.waits.${code}`) : item.waiting_reason;
}
