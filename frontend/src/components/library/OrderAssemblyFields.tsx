/** What «Assemble project» has more when it is opened from an order (spec drukarmy-prepare §3). */
import { AlertTriangle, Plus } from 'lucide-react';
import { useTranslation } from 'react-i18next';

import { Button } from '../Button';
import { NumberInput } from '../NumberInput';
import { useGroupWords } from '../projects/printGroups/groupWords';
import { MAX_COPIES, type AssembleForm, type LayerIssue, type LayerReach, type PartRow } from './assembleForm';
import { kitsLeft, kitsThatFit, leftOut, rowsToAdd, type LeftOut, type OrderAssembly } from './orderAssembly';

function Warning({ children }: { children: React.ReactNode }) {
  return (
    <p className="flex items-start gap-1 text-xs text-amber-400">
      <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
      <span className="min-w-0">{children}</span>
    </p>
  );
}

/** The files of the group that did not come in, and those of them DrukArmy has changed since. */
export function FilesOfGroup({ from, form }: { from: OrderAssembly; form: AssembleForm }) {
  const { t } = useTranslation();
  const lost = leftOut(from);
  const held = new Set(form.parts.map((row) => row.fileId));
  const newer = from.group.parts
    .flatMap((part) => part.files)
    .filter((file) => file.newer && file.library_file_id !== null && held.has(file.library_file_id))
    .map((file) => file.name);
  const why = ({ part, problem }: LeftOut) =>
    problem === 'hidden' && from.line.files_with
      ? t('prepare.why.hiddenWith', { name: from.line.files_with })
      : t(`prepare.why.${problem}`, { part });
  if (lost.length === 0 && newer.length === 0) return null;
  return (
    <div className="mb-3 space-y-2">
      {lost.length > 0 && (
        <div className="text-xs text-amber-400">
          <p id="assemble-left-out">{t('prepare.leftOut')}</p>
          <ul aria-labelledby="assemble-left-out" className="ml-5 list-disc">
            {lost.map((file, index) => (
              <li key={index} className="break-words">
                {t('prepare.leftOutFile', { name: file.file ?? file.part, why: why(file) })}
              </li>
            ))}
          </ul>
        </div>
      )}
      {newer.length > 0 && <Warning>{t('prepare.newer', { names: [...new Set(newer)].join(', ') })}</Warning>}
    </div>
  );
}

/** How many kits the project holds; a line of parts has none. */
export function KitsField({ form, onKits }: { form: AssembleForm; onKits: (kits: number) => void }) {
  const { t } = useTranslation();
  if (form.kits === undefined) return null;
  const left = kitsLeft(form);
  const fit = kitsThatFit(form);
  return (
    <div className="mb-3 flex flex-wrap items-center gap-x-3 gap-y-2 text-sm text-white">
      <label className="flex items-center gap-2">
        {t('prepare.kits')}
        <NumberInput
          integer
          min={1}
          max={MAX_COPIES}
          fallback={1}
          value={form.kits}
          onChange={onKits}
          className="w-24 rounded-md border border-bambu-dark-tertiary bg-bambu-dark px-3 py-2 text-center text-sm text-white focus:border-bambu-gray focus:outline-none"
        />
      </label>
      {left > 0 && (
        <Button variant="secondary" size="sm" onClick={() => onKits(Math.max(1, Math.min(left, fit)))}>
          {t('prepare.kitsLeft', { count: left })}
        </Button>
      )}
      {left > fit && <span className="text-xs text-bambu-gray">{t('prepare.kitsFit', { count: fit })}</span>}
    </div>
  );
}

/** The group's files that are not in the project: those with a plate, and those a person removed. */
export function FilesToAdd({ from, form, onAdd }: { from: OrderAssembly; form: AssembleForm; onAdd: (row: PartRow) => void }) {
  const { t } = useTranslation();
  const rows = rowsToAdd(from, form);
  if (rows.length === 0) return null;
  const missing = new Set(from.group.parts.filter((part) => part.state === 'no_plate').map((part) => part.part_id));
  return (
    <ul className="mt-2 space-y-1 text-xs text-bambu-gray">
      {rows.map((row) => (
        <li key={`${row.partId}:${row.fileId}`} className="flex flex-wrap items-center gap-2">
          <span className="min-w-0 break-all">
            {t(row.partId !== undefined && missing.has(row.partId) ? 'prepare.notHere' : 'prepare.hasPlate', { name: row.name })}
          </span>
          <Button variant="secondary" size="sm" onClick={() => onAdd(row)} aria-label={t('prepare.addOf', { name: row.name })}>
            <Plus className="mr-1 h-3.5 w-3.5" />
            {t('prepare.add')}
          </Button>
        </li>
      ))}
    </ul>
  );
}

/**
 * What is asked of the parts: the settings the window took, and what a person picks. `pattern` – the slicer's own
 * infill the word named, `null` – none does, `undefined` – the slicer's list is not here yet.
 */
export function AskedOfParts({ from, pattern }: { from: OrderAssembly; pattern: string | null | undefined }) {
  const { t } = useTranslation();
  const words = useGroupWords();
  const said = from.group.params;
  const type = said?.infill_type ?? null;
  const asked = [...(said ? words.settings(said) : []), ...(type !== null && pattern ? [type] : [])];
  const choose = [
    ...words.stock(said, from.line),
    ...(type !== null && pattern === null ? [words.infillType(type)] : []),
    ...words.unread(from.group),
  ];
  const line = (key: string, facts: string[]) => facts.length > 0 && <p>{t(key, { facts: facts.join(' · ') })}</p>;
  if (asked.length === 0 && choose.length === 0) return null;
  return (
    <div className="space-y-1 text-sm text-bambu-gray">
      {line('prepare.asked', asked)}
      {line('prepare.choose', choose)}
    </div>
  );
}

/** The printers that do not take the layer, and the nearest one all of them do. */
export function LayerWarning({ issue, layer, onTake }: { issue: LayerIssue; layer: number; onTake: (layer: number) => void }) {
  const { t } = useTranslation();
  const told = ({ label, nozzle, min, max }: LayerReach) => {
    const over = max !== null && layer > max;
    return t(over ? 'prepare.layer.over' : 'prepare.layer.under', { printer: label, nozzle, limit: over ? max : min, layer });
  };
  const { offer } = issue;
  return (
    <div className="flex flex-wrap items-center justify-between gap-2" role="alert">
      <div className="space-y-1">
        {[...new Set(issue.refusing.map(told))].map((text) => (
          <Warning key={text}>{text}</Warning>
        ))}
        {offer === null && <Warning>{t('prepare.layer.none')}</Warning>}
      </div>
      {offer !== null && (
        <Button variant="secondary" size="sm" onClick={() => onTake(offer)}>
          {t('prepare.layer.take', { layer: offer })}
        </Button>
      )}
    </div>
  );
}
