/** The Information page's tabs, in their order on the strip. The first is the address without `tab`. */
export const INFO_SECTIONS = ['overview', 'services', 'printers', 'data', 'support'] as const;
export type InfoSection = (typeof INFO_SECTIONS)[number];

/** The blocks other screens, saved links and the MCP answers point at by an anchor. */
export const PRINT_STATE_ANCHOR = 'print-state';
export const QUEUE_LEFTOVERS_ANCHOR = 'queue-leftovers';

/**
 * Which tab an address opens. The anchor of a known block is stronger than `tab`: every link to the
 * print-state diagnostics was written before there were tabs, and one of them is on another tab now.
 */
export function sectionFromAddress(search: string, hash: string): InfoSection {
  const anchor = hash.replace(/^#/, '');
  if (anchor === PRINT_STATE_ANCHOR || anchor.startsWith(`${PRINT_STATE_ANCHOR}-`) || anchor === QUEUE_LEFTOVERS_ANCHOR) {
    return 'printers';
  }
  const asked = new URLSearchParams(search).get('tab');
  return INFO_SECTIONS.find((section) => section === asked) ?? 'overview';
}
