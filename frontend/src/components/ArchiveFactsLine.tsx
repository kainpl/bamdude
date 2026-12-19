import type { ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { Box, Layers, PackageX, Printer } from 'lucide-react';
import type { Archive } from '../api/client';
import { hasEnergyFact } from '../utils/archiveEnergy';
import { hasWearFact } from '../utils/archiveWear';
import { ArchiveEnergyFact } from './ArchiveEnergy';
import { ArchiveWearFact } from './ArchiveWear';
import { SkipObjectsIcon } from './SkipObjectsModal';

/** The archive's filament cost. While the print runs it is the start
 *  placeholder (grams at the default price), marked `~` and explained; the
 *  figure itself is the server's, never recomputed here. */
export function ArchiveCostFigure({ archive, currency }: { archive: Archive; currency: string }) {
  const { t } = useTranslation();
  if (archive.cost == null) return null;
  const amount = `${currency}${archive.cost.toFixed(2)}`;
  // A print that did not finish and was never measured keeps one full print's figure.
  if (archive.cost_is_full_print) return <span data-hint={t('archives.costFullPrint')}>{amount}</span>;
  if (!archive.cost_is_estimate) return <span>{amount}</span>;
  return <span data-hint={t('archives.costEstimate')}>~{amount}</span>;
}

/**
 * Facts about the file itself, dot-separated under its name. This is
 * the only `minmax(0,1fr)` column, so it is the one place that can
 * absorb more text without widening the table — every other column
 * is `auto` and pushes the row out.
 *
 * Built as a list and joined rather than as a chain of conditional
 * `·` spans: with six optional items the separators are where that
 * pattern goes wrong, and a stray leading dot is the usual symptom.
 * Weight and cost carry no icon because `g` and the currency symbol
 * already identify them; layers and objects are bare numbers, so
 * they keep theirs and put the spelled-out label in the tooltip.
 *
 * One line for every place that shows a print's facts — the archive's list row and the queue's finished
 * print — so a figure added or retuned here is the same in both.
 */
export function ArchiveFactsLine({ archive, currency, onOpenObjects }: {
  archive: Archive;
  currency: string;
  /** Opens the plate's objects; without it the count is shown, not a button. */
  onOpenObjects?: () => void;
}) {
  const { t } = useTranslation();
  const facts: ReactNode[] = [];
  if (archive.sliced_for_model) {
    facts.push(
      <span key="model" className="flex items-center gap-1" data-hint={t('archives.card.slicedFor', { model: archive.sliced_for_model })}>
        <Printer className="w-2.5 h-2.5" />
        {archive.sliced_for_model}
      </span>,
    );
  }
  if (archive.filament_type || archive.filament_color) {
    facts.push(
      <span key="filament" className="flex items-center gap-1">
        {archive.filament_type}
        {archive.filament_color && (
          <span className="flex items-center gap-0.5">
            {archive.filament_color.split(',').map((color, i) => (
              <span
                key={i}
                className="w-2.5 h-2.5 rounded-full border border-black/20"
                style={{ backgroundColor: color }}
                data-hint={color}
              />
            ))}
          </span>
        )}
      </span>,
    );
  }
  if (archive.filament_used_grams) {
    facts.push(<span key="grams">{archive.filament_used_grams.toFixed(1)}g</span>);
  }
  if (archive.cost != null) {
    facts.push(<ArchiveCostFigure key="cost" archive={archive} currency={currency} />);
  }
  // Energy sits beside filament cost, as it does on the card. The
  // bolt is what keeps them apart: the filament figure carries no
  // icon, so two bare amounts in a row would read as one number split
  // in half.
  if (hasEnergyFact(archive)) {
    facts.push(
      <ArchiveEnergyFact
        key="energy"
        archive={archive}
        currency={currency}
        className="flex items-center gap-1"
        iconClassName="w-2.5 h-2.5"
      />,
    );
  }
  if (hasWearFact(archive)) {
    facts.push(
      <ArchiveWearFact
        key="wear"
        archive={archive}
        archiveId={archive.id}
        currency={currency}
        className="flex items-center gap-1"
        iconClassName="w-2.5 h-2.5"
      />,
    );
  }
  if (archive.total_layers) {
    const label = archive.total_layers === 1
      ? t('archives.card.layer', { count: archive.total_layers })
      : t('archives.card.layers', { count: archive.total_layers });
    facts.push(
      <span key="layers" className="flex items-center gap-1" data-hint={label}>
        <Layers className="w-2.5 h-2.5" />
        {archive.total_layers}
      </span>,
    );
  }
  // Either number alone renders the fact — see the card for why.
  if ((archive.object_count ?? 0) > 0 || archive.defective_count > 0) {
    facts.push(
      <span key="objects" className="flex items-center gap-1">
        {archive.object_count != null && archive.object_count > 0 && (
          <>
            {onOpenObjects ? (
              // stopPropagation: the archive row opens the archive on click.
              <button
                type="button"
                onClick={(e) => { e.stopPropagation(); onOpenObjects(); }}
                className="flex items-center gap-1 hover:text-bambu-green transition-colors"
                data-hint={t('library.plateObjects.open')}
              >
                <Box className="w-2.5 h-2.5" />
                {archive.object_count}
              </button>
            ) : (
              <span className="flex items-center gap-1" data-hint={t('archives.card.objects', { count: archive.object_count })}>
                <Box className="w-2.5 h-2.5" />
                {archive.object_count}
              </span>
            )}
            {archive.skip_objects_supported && (
              <SkipObjectsIcon className="w-2.5 h-2.5 text-bambu-green/70" />
            )}
          </>
        )}
        {/* Same line as the object count it is a share of. */}
        {archive.defective_count > 0 && (
          <span
            className="flex items-center gap-1 text-amber-400"
            data-hint={t('archives.card.defectiveTitle', { count: archive.defective_count })}
          >
            <PackageX className="w-2.5 h-2.5" />
            {archive.defective_count}
          </span>
        )}
      </span>,
    );
  }
  if (!facts.length) return null;
  return (
    <div className="flex items-center flex-wrap gap-x-1.5 gap-y-0.5 mt-0.5 text-xs text-bambu-gray">
      {facts.map((fact, i) => (
        <span key={i} className="flex items-center gap-1.5">
          {i > 0 && <span className="text-bambu-gray/50">·</span>}
          {fact}
        </span>
      ))}
    </div>
  );
}
