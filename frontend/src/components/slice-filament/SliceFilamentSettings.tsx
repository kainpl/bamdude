/**
 * The slicer's Filament tab for one filament row of the slice dialog (G01·Н §12, upstream #3878).
 *
 * The slicing slicer's own tab (`SlicerSettingsPanel`, `tab="filament"`) over the profile
 * picked for the row, flattened by the sidecar. A dual-nozzle profile holds a value per variant;
 * the slice writes a value set here only into the variants the slot prints with
 * (`variants.ts`), so the tab shows that variant's value – or, where the side or flow is not
 * fixed, each possible variant's beside its option, says where a value goes and, where a side
 * can be picked for the filament, advises it. The designer's values for the slot are switched
 * on by key, as for the process.
 */
import { useMemo } from 'react';
import { useTranslation } from 'react-i18next';
import { SlidersHorizontal } from 'lucide-react';

import SlicerSettingsPanel from '../SlicerSettingsPanel';
import type { SlicerPresetValuesReason } from '../../api/client';
import type { SlicerKind } from '../../hooks/useSlicerHealth';
import type { DesignOverride } from '../../types/plates';
import type { SettingValue } from '../../types/slicerSettings';
import type { FilamentVariantView } from './variants';

interface Props {
  slicer: SlicerKind | null;
  /** The controls' id prefix: one per row, distinct from the process panel's. */
  idPrefix: string;
  /** The row's profile as this slice reads it; `null` while it is read. */
  view: FilamentVariantView | null;
  /** False when the sidecar could not flatten the profile: the tab then shows the slicer's defaults. */
  profileResolved: boolean;
  profileReason?: SlicerPresetValuesReason;
  /** The printer profile flattened by the sidecar: the facts the tab's rules read. */
  printerValues?: Record<string, string | string[]>;
  values: Record<string, SettingValue>;
  onChange: (values: Record<string, SettingValue>, changed?: string) => void;
  valuesSetUnder?: Record<string, SlicerKind>;
  /** The designer's values for this slot, each as the variant shown holds it. */
  design: DesignOverride[];
  designSelected: Set<string>;
  onToggleDesign: (key: string, on: boolean) => void;
  designSlicer?: SlicerKind | null;
  /** A side can be picked for this filament: the way to one variant. */
  sideAdvice: boolean;
  disabled?: boolean;
}

export default function SliceFilamentSettings({
  slicer,
  idPrefix,
  view,
  profileResolved,
  profileReason,
  printerValues,
  values,
  onChange,
  valuesSetUnder,
  design,
  designSelected,
  onToggleDesign,
  designSlicer = null,
  sideAdvice,
  disabled = false,
}: Props) {
  const { t } = useTranslation();
  // Each possible variant's value, beside the option whose variants differ.
  const rowNotes = useMemo(
    () =>
      Object.fromEntries(
        Object.entries(view?.differing ?? {}).map(([key, entries]) => [
          key,
          entries.map((entry) => t('slice.filamentSettings.variantValue', entry)).join(' · '),
        ]),
      ),
    [view, t],
  );
  const variants = view?.variants ?? [];

  return (
    <div data-testid="slice-filament-tab" className="rounded border border-bambu-dark-tertiary p-3 space-y-2">
      {variants.length === 1 && (
        <p className="text-xs text-bambu-gray">{t('slice.filamentSettings.variantOne', { variant: variants[0] })}</p>
      )}
      {variants.length > 1 && (
        <p className="text-xs text-amber-700 dark:text-amber-300">
          {t('slice.filamentSettings.variantMany', { variants: variants.join(', ') })}
          {sideAdvice && ` ${t('slice.filamentSettings.pickSide')}`}
        </p>
      )}
      <SlicerSettingsPanel
        slicer={slicer}
        tab="filament"
        idPrefix={idPrefix}
        printerValues={printerValues}
        rowNotes={rowNotes}
        values={values}
        onChange={onChange}
        valuesSetUnder={valuesSetUnder}
        presetValues={view?.baseline}
        presetValuesResolved={profileResolved}
        presetValuesReason={profileReason}
        sourceOverrides={design}
        sourceSelected={designSelected}
        onToggleSource={onToggleDesign}
        sourceSlicer={designSlicer}
        disabled={disabled}
      />
    </div>
  );
}

interface ButtonProps {
  /** The row's name, for the button's accessible name. */
  filament: string;
  open: boolean;
  /** How many of the tab's values the slice is sent. */
  changed: number;
  /** A value set here is not one the slicer takes. */
  invalid: boolean;
  onToggle: () => void;
  disabled?: boolean;
}

/** The button beside a row's profile that opens its Filament tab, with what was changed there. */
export function FilamentSettingsButton({ filament, open, changed, invalid, onToggle, disabled = false }: ButtonProps) {
  const { t } = useTranslation();
  return (
    <button
      type="button"
      onClick={onToggle}
      disabled={disabled}
      aria-expanded={open}
      aria-label={t('slice.filamentSettings.open', { filament })}
      className="flex items-center gap-1.5 text-xs text-bambu-gray hover:text-white disabled:opacity-50"
    >
      <SlidersHorizontal className="w-3.5 h-3.5" aria-hidden="true" />
      <span>{t('slice.filamentSettings.title')}</span>
      {changed > 0 && <span className="text-bambu-green">{t('slice.filamentSettings.changed', { count: changed })}</span>}
      {invalid && (
        <span
          data-testid="filament-settings-invalid"
          role="img"
          aria-label={t('slice.filamentSettings.invalid')}
          data-hint={t('slice.filamentSettings.invalid')}
          className="h-2 w-2 rounded-full bg-red-500"
        />
      )}
    </button>
  );
}
