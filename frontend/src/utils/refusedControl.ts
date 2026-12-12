import type { MouseEvent } from 'react';

/**
 * A control the person's permissions refuse. It stays in the tab order (`aria-disabled`, not
 * `disabled`): a keyboard focus shows the reason as the control's hint, and a screen reader reads it
 * as its description, its name unchanged. A press does nothing. Without a reason the control is the
 * person's and nothing is added. Spread it after the control's own `onClick` and `data-hint`.
 */
export function refusedBy(reason: string | null | undefined) {
  if (!reason) return {};
  return {
    'aria-disabled': true,
    'aria-description': reason,
    'data-hint': reason,
    onClick: (event: MouseEvent) => {
      event.preventDefault();
      event.stopPropagation();
    },
  } as const;
}
