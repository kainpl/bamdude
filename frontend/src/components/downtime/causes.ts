/**
 * What the downtime dialogs share: the categories in their order, the causes'
 * query and their grouping, and the field style of the forms.
 */
import { useQuery } from '@tanstack/react-query';
import { api, type DowntimeCause, type DowntimeCauseCategory, type DowntimeCauseScope } from '../../api/client';

/** The categories in the order the backend's `CauseCategory` lists them. */
export const CAUSE_CATEGORIES: DowntimeCauseCategory[] = [
  'hotend', 'extruder', 'motion', 'bed', 'ams', 'electrics', 'firmware', 'operator', 'planned', 'other',
];

export const DOWNTIME_FIELD =
  'w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:outline-none focus:border-bambu-green';

/** Causes grouped by category: categories in order, causes by their sort order then name; empty groups dropped. */
export function byCategory(causes: DowntimeCause[]) {
  return CAUSE_CATEGORIES.map((category) => ({
    category,
    causes: causes
      .filter((cause) => cause.category === category)
      .sort((a, b) => a.sort_order - b.sort_order || a.name.localeCompare(b.name)),
  })).filter((group) => group.causes.length > 0);
}

/** The causes a record may be given, grouped: none archived, except the one it has. */
export function groupCauses(causes: DowntimeCause[], currentId: number | null = null) {
  return byCategory(causes.filter((cause) => !cause.is_archived || cause.id === currentId));
}

/**
 * The causes the pickers offer — for one printer or for the records a cause would be given to,
 * as the server decides what fits them (a cause's models and Swap Mode); without a scope, all of
 * them. The editor asks the archived ones too, under its own key.
 */
export function useDowntimeCauses(scope?: DowntimeCauseScope) {
  return useQuery({
    queryKey: ['downtime', 'causes', 'offered', scope ?? null],
    queryFn: () => api.getDowntimeCauses(false, scope),
  });
}
