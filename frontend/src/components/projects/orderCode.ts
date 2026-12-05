import type { TFunction } from 'i18next';

/**
 * An order's code as the lists and the header show it: «OR-0042 (12345)» with its external
 * ID, the bare code without one (spec workshop-variant-order-and-order-external-id, rule 7) —
 * the same form the documents' basis takes.
 */
export function orderCodeLabel(t: TFunction, code: string, externalId?: string | null): string {
  const external = externalId?.trim();
  return external ? t('orders.codeWithExternal', { code, external }) : code;
}
