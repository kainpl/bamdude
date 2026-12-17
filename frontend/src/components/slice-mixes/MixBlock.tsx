import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { AlertTriangle } from 'lucide-react';

import type { SliceMixPreview } from '../../api/client';
import type { MixedFilament } from '../../types/plates';
import { getColorName } from '../../utils/colors';
import { mixParts, mixSwatch, type MixSourceFilament } from '../../utils/mixedFilaments';
import { MixEditor, type MixEditValue } from './MixEditor';
import { brokenMixText, mixRefusalText } from './mixRefusal';

type PreviewMix = SliceMixPreview['plates'][number]['mixes'][number];

interface MixBlockProps {
  /** The project's mixes the slice prints – by the plate's geometry or by a process setting – by their slot IN THE FILE. */
  mixes: MixedFilament[];
  /** The mix preview's last answer for this body; the swatch, the broken state and the notes come from it alone. */
  preview: SliceMixPreview | undefined;
  /** The dialog's rows, with the colours this path slices with, which name the components. */
  filaments: MixSourceFilament[];
  edits: ReadonlyMap<number, MixEditValue>;
  onEdit: (slot: number, edit: MixEditValue | null) => void;
  /** The number the dialog shows for a slot IN THE FILE. */
  shown: (fileSlot: number) => number;
  disabled: boolean;
}

const NOTE =
  'flex items-start gap-2 rounded-md border p-2 border-amber-300 dark:border-amber-700/40 bg-amber-50 dark:bg-amber-900/20 text-amber-800 dark:text-amber-200';

/** A mix as the preview answers it across the sliced plates: the first plate's, broken where any plate finds it broken. */
function previewedMixes(preview: SliceMixPreview | undefined): Map<number, PreviewMix> {
  const out = new Map<number, PreviewMix>();
  for (const plate of preview?.plates ?? []) {
    for (const mix of plate.mixes) {
      const seen = out.get(mix.slot);
      if (!seen) out.set(mix.slot, mix);
      else if (!seen.broken && mix.broken) out.set(mix.slot, { ...seen, broken: mix.broken });
    }
  }
  return out;
}

/**
 * The project's mixes this slice prints, under the filament rows and apart from them (G01·Н §9–§11):
 * each with its swatch, its components and their shares, Bambu Studio's broken-mix check and a
 * «Tune» that opens the editor. The swatch, the broken state, the sublayer indicator and the variable
 * layer height warning come only from the mix preview – the dialog works none of them out itself.
 */
export function MixBlock({ mixes, preview, filaments, edits, onEdit, shown, disabled }: MixBlockProps) {
  const { t } = useTranslation();
  const [open, setOpen] = useState<number | null>(null);
  if (mixes.length === 0) return null;

  const previewed = previewedMixes(preview);
  const printing = (preview?.plates ?? []).filter((plate) => plate.mixes.length > 0);
  const sublayerOff = printing.some((plate) => plate.sublayer === false);
  const variableHeight = printing.some((plate) => plate.sublayer === true && plate.variable_layer_height);
  const refusal = preview?.refusal
    ? (mixRefusalText(t, preview.refusal_code, preview.refusal_facts ?? {}, shown) ?? preview.refusal)
    : null;
  const name = (slot: number) => {
    const filament = filaments.find((f) => f.slot_id === slot);
    return filament?.color ? getColorName(filament.color, filament.type) : t('mixedFilaments.filament', { slot: shown(slot) });
  };

  return (
    <div data-testid="slice-mix-block" className="space-y-2 rounded-md border border-bambu-dark-tertiary p-2">
      <p className="text-xs font-medium text-white">{t('slice.mixes.title')}</p>
      {sublayerOff && (
        <p role="status" className={`${NOTE} text-xs`}>
          {t('slice.mixes.sublayerOff')}
        </p>
      )}
      {variableHeight && (
        <p role="status" className={`${NOTE} text-xs`}>
          {t('slice.mixes.variableLayerHeight')}
        </p>
      )}
      {refusal && (
        <p role="status" className={`${NOTE} text-xs`}>
          <AlertTriangle className="w-4 h-4 flex-shrink-0 mt-0.5" aria-hidden="true" />
          <span className="min-w-0 break-words">{refusal}</span>
        </p>
      )}
      {mixes.map((mix) => {
        const edit = edits.get(mix.slot) ?? null;
        const answer = previewed.get(mix.slot);
        // The row reads as the mix will print: the edit's shares and range.
        const tuned: MixedFilament = {
          ...mix,
          ratios: edit?.ratios ? edit.ratios.map((share) => share / 100) : mix.ratios,
          gradient: edit?.gradient ?? mix.gradient,
        };
        const parts = mixParts(tuned, filaments).map((part) =>
          part.bottom != null && part.top != null
            ? t('mixedFilaments.componentGradient', { name: name(part.slot), bottom: part.bottom, top: part.top })
            : part.share != null
              ? t('mixedFilaments.component', { name: name(part.slot), share: part.share })
              : name(part.slot),
        );
        const broken = answer?.broken ? brokenMixText(t, answer.broken, shown(mix.slot)) : null;
        const isOpen = open === mix.slot;
        return (
          <div key={mix.slot} data-testid="slice-mix-row" className="text-xs">
            <div className="flex items-center gap-2 min-w-0">
              {answer ? (
                <span
                  data-testid="slice-mix-swatch"
                  className="inline-block w-3 h-3 rounded-sm border border-bambu-dark-tertiary flex-shrink-0"
                  style={{
                    background: mixSwatch(
                      { ...tuned, colour: answer.colour, ratios: answer.ratios.length ? answer.ratios : tuned.ratios, gradient: answer.gradient },
                      filaments,
                    ),
                  }}
                />
              ) : (
                <span
                  data-testid="slice-mix-swatch-pending"
                  data-hint={t('slice.mixes.colourPending')}
                  className="inline-block w-3 h-3 rounded-sm border border-dashed border-bambu-gray flex-shrink-0"
                />
              )}
              <span className="text-white shrink-0">{t('mixedFilaments.label', { slot: shown(mix.slot) })}</span>
              {mix.type && <span className="text-bambu-gray shrink-0">{mix.type}</span>}
              <span className="text-bambu-gray truncate min-w-0">{parts.join(' · ')}</span>
              {edit && <span className="text-bambu-green shrink-0">{t('slice.mixes.tuned')}</span>}
              <button
                type="button"
                onClick={() => setOpen(isOpen ? null : mix.slot)}
                aria-expanded={isOpen}
                disabled={disabled}
                className="ml-auto shrink-0 text-bambu-green hover:underline disabled:opacity-40"
              >
                {isOpen ? t('common.close') : t('slice.mixes.tune')}
              </button>
            </div>
            {broken && (
              <p className="mt-1 text-red-600 dark:text-red-400" role="status">
                {broken}
              </p>
            )}
            {isOpen && (
              <MixEditor mix={mix} edit={edit} name={name} onChange={(next) => onEdit(mix.slot, next)} disabled={disabled} />
            )}
          </div>
        );
      })}
    </div>
  );
}
