import { useTranslation } from 'react-i18next';

import type { DrukArmyChangesLine } from '../../api/client';
import { PARAM_KEYS, useParamWords, type ParamKey } from '../products/detail/paramWords';

/** What nobody could read stands apart from the rest, under the same names. */
const flat = (said: unknown) => {
  const { unread, ...read } = (said ?? {}) as Record<string, unknown>;
  return { ...read, ...(unread as Record<string, unknown> | undefined) };
};
const isEmpty = (said: unknown) => said === null || said === undefined;

/** Two sets of print parameters by what is another in them: «Walls: 3 → 4». */
export function useParamChanges() {
  const { t } = useTranslation();
  const words = useParamWords();
  const value = (key: ParamKey, said: unknown) => (isEmpty(said) ? '–' : words.value(key, said));
  return (was: unknown, now: unknown): string[] => {
    const [before, after] = [flat(was), flat(now)];
    return PARAM_KEYS.filter((key) => !isEmpty(before[key]) || !isEmpty(after[key]))
      .map((key) => t('drukarmyOrder.note.change', { name: words.name(key), ours: value(key, before[key]), theirs: value(key, after[key]) }));
  };
}

/** Two contents of a ready 3MF by what is another in them: «lid ×4 → ×6, + bush ×2, − hook ×2». */
export function contentChanges(was: [string, number][], now: [string, number][]): string {
  const [before, after] = [new Map(was), new Map(now)];
  return [
    ...was.filter(([name, count]) => after.has(name) && after.get(name) !== count).map(([name, count]) => `${name} ×${count} → ×${after.get(name)}`),
    ...now.filter(([name]) => !before.has(name)).map(([name, count]) => `+ ${name} ×${count}`),
    ...was.filter(([name]) => !after.has(name)).map(([name, count]) => `− ${name} ×${count}`),
  ].join(', ');
}

const KINDS = ['added', 'removed', 'count', 'params', 'contents'] as const;

/** How many changes of each kind a list has: «added 1, removed 2». */
export function useChangeCounts() {
  const { t } = useTranslation();
  return (changes: DrukArmyChangesLine) =>
    KINDS.filter((kind) => changes[kind] > 0).map((kind) => t(`drukarmyChanges.counts.${kind}`, { number: changes[kind] })).join(', ');
}
