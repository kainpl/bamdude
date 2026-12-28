import { useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { ArrowRight } from 'lucide-react';
import type { PartDiff, PlateComparison, VersionComparison, VersionPlateSummary } from '../../api/client';
import { formatDuration } from '../../utils/date';
import { Button } from '../Button';
import { Select } from '../Select';

/**
 * The comparison of a new version with the current one, and the operator's answers (spec library-file-new-version
 * r3, §2): every plate's pair — an ambiguous plate waits for a choice —, how each part changed, and «the same part
 * under a new name?» offers, which start unchecked. Nothing is written here; ``onDecide`` carries the answers.
 */
export function VersionPairingStep({
  comparison,
  onDecide,
  busy = false,
}: {
  comparison: VersionComparison;
  onDecide: (platePairs: Record<number, number | null>, acceptedRenames: Array<[string, string]>) => void;
  busy?: boolean;
}) {
  const { t } = useTranslation();
  // Old plate → the operator's choice for an ambiguous plate ("" = not chosen yet, "gone" = no pair).
  const [choices, setChoices] = useState<Record<number, string>>({});
  const [renames, setRenames] = useState<Set<string>>(new Set());
  const ambiguous = useMemo(() => comparison.plates.filter((plate) => plate.kind === 'ambiguous'), [comparison]);
  const ready = ambiguous.every((plate) => plate.old !== null && (choices[plate.old] ?? '') !== '');

  const decide = () => {
    const pairs: Record<number, number | null> = {};
    for (const plate of ambiguous) {
      if (plate.old === null) continue;
      const choice = choices[plate.old];
      pairs[plate.old] = choice === 'gone' ? null : Number(choice);
    }
    const accepted = comparison.renames
      .filter((offer) => renames.has(`${offer.old_key}\u0000${offer.new_key}`))
      .map((offer) => [offer.old_key, offer.new_key] as [string, string]);
    onDecide(pairs, accepted);
  };

  return (
    <div className="space-y-4">
      <p className="text-sm text-white font-medium">{t('fileManager.version.pairing.title')}</p>
      <ul className="space-y-3">
        {comparison.plates.map((plate) => (
          <li key={`${plate.old ?? 'x'}-${plate.new ?? 'x'}`} className="p-3 bg-bambu-dark rounded-lg space-y-2">
            <PlateHeader
              plate={plate}
              choice={plate.old !== null ? choices[plate.old] ?? '' : ''}
              taken={takenBy(choices, plate.old)}
              onChoose={(value) => plate.old !== null && setChoices((prev) => ({ ...prev, [plate.old as number]: value }))}
            />
            {plate.new_summary && <SummaryLine summary={plate.new_summary} />}
            {plate.parts.length > 0 && (
              <ul className="text-xs space-y-0.5">
                {plate.parts.map((part) => (
                  <li key={part.key} className="flex justify-between gap-2">
                    <span className="text-white truncate">{part.name}</span>
                    <span className={part.kind === 'same' ? 'text-bambu-gray' : 'text-amber-700 dark:text-amber-400'}>
                      <PartChange part={part} />
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </li>
        ))}
      </ul>

      {comparison.renames.length > 0 && (
        <div className="space-y-1">
          <p className="text-sm text-white">{t('fileManager.version.pairing.renames')}</p>
          <p className="text-xs text-bambu-gray">{t('fileManager.version.pairing.renameHint')}</p>
          {comparison.renames.map((offer) => {
            const key = `${offer.old_key}\u0000${offer.new_key}`;
            return (
              <label key={key} className="flex items-center gap-2 cursor-pointer">
                <input
                  type="checkbox"
                  checked={renames.has(key)}
                  onChange={(e) =>
                    setRenames((prev) => {
                      const next = new Set(prev);
                      if (e.target.checked) next.add(key);
                      else next.delete(key);
                      return next;
                    })
                  }
                  className="accent-bambu-green w-4 h-4"
                />
                <span className="text-sm text-white">
                  {t('fileManager.version.pairing.rename', { old: offer.old_name, new: offer.new_name, count: offer.count })}
                </span>
              </label>
            );
          })}
        </div>
      )}

      <div className="flex justify-end">
        <Button onClick={decide} disabled={!ready || busy}>
          {t('fileManager.version.pairing.save')}
        </Button>
      </div>
    </div>
  );
}

/** The new plates other ambiguous plates already took: one new plate answers one old plate (the server refuses a
 * pair named twice), so a taken plate is offered disabled. */
function takenBy(choices: Record<number, string>, old: number | null): Set<string> {
  return new Set(
    Object.entries(choices)
      .filter(([plate, value]) => Number(plate) !== old && value !== '' && value !== 'gone')
      .map(([, value]) => value),
  );
}

function PlateHeader({
  plate,
  choice,
  taken,
  onChoose,
}: {
  plate: PlateComparison;
  choice: string;
  taken: Set<string>;
  onChoose: (value: string) => void;
}) {
  const { t } = useTranslation();
  if (plate.kind === 'ambiguous' && plate.old !== null) {
    const id = `version-plate-${plate.old}`;
    return (
      <div className="flex items-center gap-2 flex-wrap">
        <label htmlFor={id} className="text-sm text-white">
          {t('fileManager.version.pairing.choose', { old: shown(plate.old) })}
        </label>
        <Select size="sm" tone="raised" id={id} value={choice} onChange={(e) => onChoose(e.target.value)}>
          <option value="">{t('fileManager.version.pairing.choosePlaceholder')}</option>
          {plate.candidates.map((candidate) => (
            <option key={candidate} value={String(candidate)} disabled={taken.has(String(candidate))}>
              {t('fileManager.version.pairing.plate', { n: shown(candidate) })}
            </option>
          ))}
          <option value="gone">{t('fileManager.version.pairing.noPair')}</option>
        </Select>
      </div>
    );
  }
  if (plate.kind === 'vanished') {
    return <p className="text-sm text-amber-700 dark:text-amber-400">{t('fileManager.version.pairing.vanished', { old: shown(plate.old) })}</p>;
  }
  if (plate.kind === 'added') {
    return <p className="text-sm text-white">{t('fileManager.version.pairing.added', { new: shown(plate.new) })}</p>;
  }
  return (
    <p className="text-sm text-white flex items-center gap-1">
      {t('fileManager.version.pairing.plate', { n: shown(plate.old) })}
      <ArrowRight className="w-3 h-3 text-bambu-gray" />
      {t('fileManager.version.pairing.plate', { n: shown(plate.new) })}
    </p>
  );
}

/** A one-plate file's plate is keyed 0 by the server; the operator knows it as plate 1. */
function shown(plate: number | null): number | null {
  return plate === 0 ? 1 : plate;
}

function PartChange({ part }: { part: PartDiff }) {
  const { t } = useTranslation();
  if (part.kind === 'count_changed') return <>{`${part.old} → ${part.new}`}</>;
  return <>{t(`fileManager.version.pairing.part.${part.kind}`)}</>;
}

function SummaryLine({ summary }: { summary: VersionPlateSummary }) {
  const { t } = useTranslation();
  // A mesh: no filament, no weight, nothing sliced.
  if (!summary.sliced && summary.filaments.length === 0 && summary.grams === null) return null;
  const bits = [
    t('fileManager.version.pairing.slots', { count: summary.filaments.length }),
    summary.grams !== null ? t('fileManager.version.pairing.grams', { grams: Math.round(summary.grams * 10) / 10 }) : null,
    summary.time_seconds !== null ? formatDuration(summary.time_seconds, t) : null,
    summary.model,
    summary.nozzle !== null ? t('fileManager.version.pairing.nozzle', { nozzle: summary.nozzle }) : null,
    summary.sliced ? t('fileManager.version.pairing.sliced') : t('fileManager.version.pairing.unsliced'),
  ].filter(Boolean);
  return <p className="text-xs text-bambu-gray">{bits.join(' · ')}</p>;
}
