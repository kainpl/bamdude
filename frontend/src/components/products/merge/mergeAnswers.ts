import type { MergeAnswers, ProductMergePreview } from '../../../api/client';

export type MergePoint = keyof MergeAnswers;

const FIELD: Partial<Record<MergePoint, string>> = { groups: 'group', options: 'option', parts: 'part' };

/** What the server calls the question: `option:23`. */
export const field = (point: MergePoint, id: number) => `${FIELD[point] ?? point}:${id}`;

const without = <T,>(said: Record<number, T> | undefined, ids: number[]): Record<number, T> =>
  Object.fromEntries(Object.entries(said ?? {}).filter(([id]) => !ids.includes(Number(id))));

/**
 * What a person has said, with one more answer. A group that becomes another one voids what was said of its
 * own variants, and of what the first product is in it; everything else stands.
 */
export function answer<P extends MergePoint>(
  said: Partial<MergeAnswers>,
  shown: ProductMergePreview,
  point: P,
  id: number,
  value: MergeAnswers[P][number],
): Partial<MergeAnswers> {
  const next = { ...said, [point]: { ...said[point], [id]: value } };
  if (point !== 'groups') return next;
  const was = (said.groups?.[id] ?? shown.answers.groups[id])?.to;
  if ((value as MergeAnswers['groups'][number]).to === was) return next;
  const own = shown.second.groups.find((group) => group.id === id)?.options.map((option) => option.id) ?? [];
  return { ...next, options: without(said.options, own), first_as: without(said.first_as, [id]) };
}

/** The variants the first product does not sell yet, by name. */
export function newVariants({ second, answers }: ProductMergePreview): string[] {
  const names = second.groups.flatMap((group) => {
    const isNew = answers.groups[group.id]?.to == null;
    const first = answers.first_as[group.id]?.to;
    return group.options
      .filter(({ id }) => answers.options[id]?.to == null && !(isNew && id === first))
      .map((option) => answers.options[option.id]?.name || option.name);
  });
  const standing = Object.values(answers.standing).filter((one) => one.to === null && one.name);
  return [...names, ...standing.map((one) => one.name as string)];
}
