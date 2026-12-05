import type { TFunction } from 'i18next';
import type { LineConfiguration, LineMode } from '../../api/client';

/** The accent a configuration caption takes when it says something other than «standard»
 *  — a kit that differs, or a line of loose parts (WS-13 E4 B02; the issue dialog too, E6). */
export const CONFIG_ACCENT_CLASS = 'text-amber-700 dark:text-amber-400';

/** Whether a line's kit differs from the product's standard: an option that is not the
 *  default, or a per-unit count that was changed. */
export function isNonStandardConfiguration(configuration: LineConfiguration | null | undefined): boolean {
  return (
    configuration != null &&
    (configuration.choices.some((c) => !c.is_default) || configuration.changed_parts.length > 0)
  );
}

/**
 * The caption under a line's product (spec workshop-product-variants, rule 26, as
 * changed by order-line-edit-one-dialog): EVERY chosen option, the standard ones too,
 * and how many parts changed, from the names the server sent — composed here, in the
 * reader's language. An operator who picked a kind, a type and a weight reads all three
 * (owner 2026-12-05); whether the kit differs from the standard is the accent's to say
 * (`isNonStandardConfiguration`), not left-out options.
 *
 * A product without variants and without changes says nothing.
 */
export function lineConfigLabel(
  configuration: LineConfiguration | undefined,
  mode: LineMode | undefined,
  t: TFunction,
): string {
  if (mode === 'parts') return t('orders.lineConfig.partsOnly');
  const choices = configuration?.choices ?? [];
  const changed = configuration?.changed_parts ?? [];
  const bits = choices.map((c) => `${c.group_name}: ${c.option_name}`);
  if (changed.length) bits.push(t('orders.lineConfig.changedParts', { count: changed.length }));
  return bits.join(' · ');
}
