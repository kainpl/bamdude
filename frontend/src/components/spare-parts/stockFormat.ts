/**
 * How the stock's figures read: a quantity without float noise, what is left of an item (new and
 * used parts for an installable one, the quantity with its unit for a consumable), today's date
 * for a date field. The figures themselves are the server's; nothing here adds them up.
 */
import type { TFunction } from 'i18next';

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
