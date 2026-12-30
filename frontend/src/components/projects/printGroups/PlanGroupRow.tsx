import { useTranslation } from 'react-i18next';
import { AlertTriangle } from 'lucide-react';

import type { LinePrintGroups, PlanPartCount, PrintGroup } from '../../../api/client';
import { LivePartThumb } from '../../PartThumb';
import { GroupActions } from './GroupActions';
import { GroupParams } from './GroupParams';
import { unslicedPlates } from './groupRows';

interface PlanGroupRowProps {
  line: LinePrintGroups;
  group: PrintGroup;
  parts: PlanPartCount[];
  /** The product's linked files nobody sliced; the group's own models and projects are not told again. */
  notSliced: string[];
}

/** Parts the plan has no plate for and one project can hold: one row, with the button that makes the project. */
export function PlanGroupRow({ line, group, parts, notSliced }: PlanGroupRowProps) {
  const { t } = useTranslation();
  const { material } = line;
  const waiting = unslicedPlates(group).map((plate) => plate.name);
  const known = new Set(line.groups.flatMap((one) => [...one.parts.flatMap((part) => part.files), ...one.plates]).map((file) => file.name));
  const others = notSliced.filter((name) => !known.has(name));
  const said = [
    ...group.parts
      .filter((part) => part.wrong_material.length > 0)
      .map((part) => t('prepare.wrongMaterial', { part: part.name, materials: part.wrong_material.join(', ') })),
    ...(waiting.length > 0 ? [t('prepare.assembled', { names: waiting.join(', ') })] : []),
    ...(others.length > 0 ? [t('orders.plan.notSlicedInline', { files: others.join(', ') })] : []),
  ];
  const names = parts.map((part) => t('prepare.partCount', { name: part.name, count: part.count })).join(', ');
  return (
    <div
      data-testid={`plan-group-${line.line_id}-${group.number}`}
      className="mt-2.5 flex items-center gap-2 flex-wrap rounded-lg border border-amber-500/35 bg-amber-500/10 px-3 py-2.5 text-[13px] text-amber-700 dark:text-amber-400"
    >
      <AlertTriangle className="w-4 h-4 shrink-0" aria-hidden />
      <span className="flex flex-wrap gap-1 empty:hidden">
        {parts.map((part) => (
          <LivePartThumb key={part.part_id} partId={part.part_id} image={part.image} name={part.name} size="xs" />
        ))}
      </span>
      <span className="min-w-[12rem] flex-1 break-words">
        {material !== null ? t('prepare.noPlateForIn', { parts: names, material }) : t('prepare.noPlateFor', { parts: names })}
        {' · '}
        <GroupParams line={line} group={group} materialSaid />
        {said.map((fact) => ` · ${fact}`)}
      </span>
      <GroupActions line={line} group={group} />
    </div>
  );
}
