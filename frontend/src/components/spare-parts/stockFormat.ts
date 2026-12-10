/**
 * How the stock's figures read: a quantity without float noise, what is left of an item (new and
 * used parts for an installable one, the quantity with its unit for a consumable), today's date
 * for a date field. The figures themselves are the server's; nothing here adds them up.
 */
import type { TFunction } from 'i18next';
import type { SparePartAct, SparePartActKind } from '../../api/client';

/** An act's kind as it reads: a move (a part put on from another printer) says so. Whether an act
 *  can be reversed is the server's to say (`reversible` on the act), never a list here. */
export function actKindLabel(act: Pick<SparePartAct, 'kind' | 'moved_from'>, t: TFunction): string {
  return act.kind === 'install' && act.moved_from ? t('spareParts.act.move') : t(`spareParts.actKind.${act.kind}`);
}

export const ACT_KINDS: readonly SparePartActKind[] = [
  'receipt',
  'install',
  'return',
  'retire',
  'repair',
  'issue',
  'loss',
  'inventory',
  'before_tracking',
  'reversal',
];

/** `2`, `0.5`, `1.25` — at most three decimals, no trailing zeros. */
export function formatQuantity(value: number): string {
  return String(Number(value.toFixed(3)));
}

/** «new 2 · used 1» for an installable item, else «0.5 m». */
export function remainingText(
  row: { installable: boolean; new: number; used: number; unit: string },
  t: TFunction,
): string {
  if (row.installable) return t('spareParts.stock.remainingInstallable', { new: formatQuantity(row.new), used: row.used });
  return `${formatQuantity(row.new)} ${row.unit}`;
}

/** Today in the browser's calendar, as a date field holds it (`2026-12-10`). */
export function todayValue(): string {
  const now = new Date();
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}

/** A chosen day as the moment the server keeps: null for today (the server's now), else noon of that day. */
export function dayMoment(day: string): string | null {
  if (!day || day === todayValue()) return null;
  const [year, month, date] = day.split('-').map(Number);
  return new Date(year, month - 1, date, 12, 0, 0).toISOString();
}

/** The start of a local day, and of the day after, as the server's UTC instants (a period filter). */
export function dayStart(day: string): string {
  return new Date(`${day}T00:00`).toISOString();
}
export function dayAfter(day: string): string {
  const next = new Date(`${day}T00:00`);
  next.setDate(next.getDate() + 1);
  return next.toISOString();
}
