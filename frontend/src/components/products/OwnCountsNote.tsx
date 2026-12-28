import { Fragment } from 'react';
import type { OwnCount } from '../../api/client';

/** The own counts of a part beside its general one: «× 4» and, small, «600 – 6, 1200 – 8» (spec
 *  drukarmy-orders, §3). Nothing for a part without any. A count never stands on another line than
 *  the end of its option's name. */
export function OwnCountsNote({ counts }: { counts: readonly OwnCount[] | undefined }) {
  if (!counts || counts.length === 0) return null;
  return (
    <small data-testid="part-own-counts" className="ml-2 whitespace-normal text-xs text-bambu-gray">
      {counts.map((count, index) => (
        <Fragment key={count.option}>
          {index > 0 && ', '}
          {count.option}
          <span className="whitespace-nowrap">{`\u00a0– ${count.qty}`}</span>
        </Fragment>
      ))}
    </small>
  );
}
