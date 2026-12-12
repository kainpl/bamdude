import { expect } from 'vitest';

/**
 * A control the person's permissions refuse (`utils/refusedControl`): it stays in the tab order and
 * says why – as its hint and as its accessible description – its name unchanged.
 */
export function expectRefused(element: HTMLElement, reason: string) {
  expect(element).not.toHaveAttribute('disabled');
  expect(element).toHaveAttribute('aria-disabled', 'true');
  expect(element).toHaveAttribute('aria-description', reason);
  expect(element).toHaveAttribute('data-hint', reason);
  element.focus();
  expect(element).toHaveFocus();
}
