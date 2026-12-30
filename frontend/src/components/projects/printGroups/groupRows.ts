import type { LinePrintGroups, PlanPartCount, PrintGroup, PrintGroupPlate } from '../../../api/client';

/** What the plan has no plate for: parts that can be assembled together, or one without a model. */
export type PlanGap = { kind: 'group'; group: PrintGroup; parts: PlanPartCount[] } | { kind: 'part'; part: PlanPartCount };

const copiesIn = (group: PrintGroup, partId: number) =>
  group.parts
    .filter((part) => part.part_id === partId)
    .flatMap((part) => part.files)
    .reduce((sum, file) => sum + file.count, 0);

/** `line` – undefined while the groups are not here: every part is told by itself. */
export function groupRows(unsatisfiable: PlanPartCount[], line: LinePrintGroups | undefined): PlanGap[] {
  const groups = line?.groups ?? [];
  const holding = (partId: number) => groups.filter((group) => group.parts.some((part) => part.part_id === partId));
  /** A part whose files ask different things stands in several groups: each has its own files' copies. */
  const inGroup = (group: PrintGroup, part: PlanPartCount): PlanPartCount => {
    const all = holding(part.part_id).reduce((sum, one) => sum + copiesIn(one, part.part_id), 0);
    const own = copiesIn(group, part.part_id);
    return own === all ? part : { ...part, count: Math.ceil((part.count * own) / all) };
  };
  return [
    ...groups.flatMap((group): PlanGap[] => {
      const parts = unsatisfiable.filter((part) => holding(part.part_id).includes(group)).map((part) => inGroup(group, part));
      return parts.length > 0 ? [{ kind: 'group', group, parts }] : [];
    }),
    ...unsatisfiable.filter((part) => holding(part.part_id).length === 0).map((part): PlanGap => ({ kind: 'part', part })),
  ];
}

export interface UnslicedPlate extends PrintGroupPlate {
  library_file_id: number;
}

/** The projects of the group that only wait to be sliced: each makes a part no sliced file does. */
export function unslicedPlates(group: PrintGroup): UnslicedPlate[] {
  const waiting = group.parts.filter((part) => part.state === 'assembled').map((part) => part.part_id);
  return group.plates.filter(
    (plate): plate is UnslicedPlate => plate.library_file_id !== null && waiting.some((id) => (plate.counts[id] ?? 0) > 0),
  );
}
