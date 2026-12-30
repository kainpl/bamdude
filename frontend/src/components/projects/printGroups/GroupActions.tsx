import { useTranslation } from 'react-i18next';
import { Cog, LayoutGrid } from 'lucide-react';

import type { LinePrintGroups, PrintFileProblem, PrintGroup } from '../../../api/client';
import { Button } from '../../Button';
import { unslicedPlates } from './groupRows';
import { usePrepare } from './prepareContext';

/** What a person can wait for comes first, what they can ask somebody about next. */
const PROBLEMS: PrintFileProblem[] = ['loading', 'hidden', 'not_loaded', 'too_large', 'no_step'];

/** The buttons of a group, by its state; when none of its files is usable – why. */
export function GroupActions({ line, group }: { line: LinePrintGroups; group: PrintGroup }) {
  const { t } = useTranslation();
  const prepare = usePrepare();
  if (!prepare) return null;

  const problems = new Set(group.parts.flatMap((part) => part.files).map((file) => file.problem));
  const usable = problems.has(null);
  const missing = group.state === 'no_plate';
  const problem = usable ? undefined : PROBLEMS.find((one) => problems.has(one));
  const why =
    problem === undefined
      ? null
      : problem === 'hidden'
        ? line.files_with
          ? t('prepare.filesWith', { name: line.files_with })
          : t('prepare.filesHidden')
        : missing
          ? t('prepare.cannot', { why: t(`prepare.why.${problem}`) })
          : null;
  const plates = prepare.canSlice ? unslicedPlates(group) : [];
  const assembles = prepare.canAssemble && (usable || (missing && problem !== 'hidden'));

  return (
    <div className="flex flex-wrap items-center justify-end gap-2">
      {why && <span className="text-xs">{why}</span>}
      {plates.map((plate) => (
        <Button
          key={plate.library_file_id}
          size="sm"
          onClick={() => prepare.slice({ id: plate.library_file_id, name: plate.name ?? '', assembled: true })}
          aria-label={t('fileManager.assemble.sliceFile', { name: plate.name })}
          data-hint={plate.name ?? undefined}
        >
          <Cog className="mr-1 h-3.5 w-3.5" />
          {t('slice.action')}
        </Button>
      ))}
      {assembles && (
        <Button size="sm" variant="secondary" disabled={!usable} onClick={() => prepare.assemble(line, group)}>
          <LayoutGrid className="mr-1 h-3.5 w-3.5" />
          {t(missing ? 'fileManager.assemble.action' : 'prepare.more')}
        </Button>
      )}
    </div>
  );
}
