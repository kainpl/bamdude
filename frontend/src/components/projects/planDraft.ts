import type { LinePlan, PlanRow } from '../../api/client';
import type { SplitByRow } from './planMath';

/** What the plan's editor holds for one line. */
export interface LineDraft {
  counts: Record<number, number>;
  /** The plates the plan does not list for the line. */
  added: PlanRow[];
  split: SplitByRow;
}

/** An edit that leaves a line of the plan with exactly these prints: what it lists and they do not name is zero. */
export function linesDraft(baseline: LinePlan, rows: PlanRow[]): LineDraft {
  const byPlate = new Map(rows.map((row) => [row.plate_id, row.count]));
  const represented = new Set<number>();
  const counts: Record<number, number> = {};
  const split: SplitByRow = {};
  for (const row of baseline.rows) {
    const ids = [row.plate_id, ...row.alternatives.map((alt) => alt.plate_id)];
    ids.forEach((id) => represented.add(id));
    counts[row.plate_id] = ids.reduce((sum, id) => sum + (byPlate.get(id) ?? 0), 0);
    // The fleet may use equal-yield files on several models. Preserve those
    // exact runs in the existing split editor, rather than merging everything
    // onto the first file or adding a duplicate row for an alternative.
    if (ids.slice(1).some((id) => (byPlate.get(id) ?? 0) > 0)) {
      split[row.plate_id] = Object.fromEntries(ids.map((id) => [id, byPlate.get(id) ?? 0]));
    }
  }
  const added = rows.filter((row) => !represented.has(row.plate_id));
  for (const row of added) counts[row.plate_id] = row.count;
  return { counts, added, split };
}
