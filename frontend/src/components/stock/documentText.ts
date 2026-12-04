import type { TFunction } from 'i18next';
import type { DispatchNoteLine } from '../../api/client';
import { parseUTCDate } from '../../utils/date';

/** What the paper says of a line's configuration: the options that differ from the standard
 *  and each changed part by name — a document names what was handed over, where the order
 *  line's caption only counts the changes (final review M11). */
export function configurationText(line: DispatchNoteLine, t: TFunction): string {
  if (line.part_name) return '';
  const choices = line.configuration.choices ?? [];
  const bits = choices.filter((c) => !c.is_default).map((c) => `${c.group_name}: ${c.option_name}`);
  for (const part of line.configuration.changed_parts ?? []) {
    bits.push(t('stock.dispatchNote.changedPart', { name: part.name, qty: part.qty }));
  }
  if (bits.length) return bits.join(' · ');
  return choices.length ? t('orders.lineConfig.standard') : '';
}

/** A document's date as the paper writes it — «4 December 2026». */
export function documentDate(createdAt: string, language: string): string {
  const date = parseUTCDate(createdAt);
  return date
    ? date.toLocaleDateString(language === 'uk' ? 'uk-UA' : 'en-GB', { day: 'numeric', month: 'long', year: 'numeric' })
    : '';
}
