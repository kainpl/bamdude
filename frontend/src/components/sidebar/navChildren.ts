import type { Permission } from '../../api/client';

/** A count whose colour is its kind's; the number comes from `useWorkshopBadges`, `useDowntimeSummary` or `useSparePartsSummary`. */
type ToneByKind = 'activeOrders' | 'draftProducts' | 'stockBelowMin' | 'recordsWithoutCause' | 'sparePartsBelowMin';

/**
 * A badge a sidebar child may carry. `maintenanceTasks` (the Maintenance overview) brings its own
 * colour and hint: it is coloured by the worst of what it counts, as the section's dot.
 */
export type NavBadgeKind = ToneByKind | 'maintenanceTasks';

/** A count with its colour and what its hint says. */
export interface NavCountMark {
  count: number;
  tone: 'red' | 'yellow' | 'green';
  hint: string;
}

/** The children's counts: a number for a kind coloured by its kind, the whole mark for `maintenanceTasks`. */
export type NavBadges = { [K in ToneByKind]?: number } & { maintenanceTasks?: NavCountMark | null };

/** The colour of a count by the worst of what it counts: an error red, a warning yellow, else green. */
export function levelTone(level: { error?: boolean; warning?: boolean }): 'red' | 'yellow' | 'green' {
  return level.error ? 'red' : level.warning ? 'yellow' : 'green';
}

/**
 * A child's count colour: green counts work in hand (active orders), yellow asks for attention –
 * a draft to finish, stock or spare parts to refill, a downtime record to give its cause.
 */
export const NAV_BADGE_TONE: Record<ToneByKind, 'green' | 'yellow'> = {
  activeOrders: 'green',
  draftProducts: 'yellow',
  stockBelowMin: 'yellow',
  recordsWithoutCause: 'yellow',
  sparePartsBelowMin: 'yellow',
};

/**
 * A child of a sidebar item (spec workshop-nav, rule 1). No icon of its own;
 * `match` lights it on its list AND on its detail pages, so the parent knows
 * the user is inside its section.
 */
export interface NavChild {
  id: string;
  to: string;
  labelKey: string;
  match: RegExp;
  badge?: NavBadgeKind;
  /** The read that shows this entry (WS-13 E13 O13) — each child by its own domain's read. */
  permission?: Permission;
}

/** The child the current path belongs to, or null outside the section. */
export function activeChildId(children: readonly NavChild[], pathname: string): string | null {
  return children.find((child) => child.match.test(pathname))?.id ?? null;
}
