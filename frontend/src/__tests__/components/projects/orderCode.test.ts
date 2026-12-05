import { describe, it, expect } from 'vitest';
import i18n from '../../../i18n';
import { orderCodeLabel } from '../../../components/projects/orderCode';

// Spec workshop-variant-order-and-order-external-id, rule 7.
describe('orderCodeLabel', () => {
  const t = i18n.getFixedT('en');

  it('puts the external ID in brackets after the code', () => {
    expect(orderCodeLabel(t, 'OR-0042', '12345')).toBe('OR-0042 (12345)');
  });

  it('is the bare code without an ID, whatever says «none»', () => {
    for (const none of [null, undefined, '', '   ']) {
      expect(orderCodeLabel(t, 'OR-0042', none)).toBe('OR-0042');
    }
  });
});
