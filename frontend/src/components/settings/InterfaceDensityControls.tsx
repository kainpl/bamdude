import { useId } from 'react';
import { useTranslation } from 'react-i18next';
import { NumberInput } from '../NumberInput';
import {
  DENSITY_COMPACT,
  DENSITY_STANDARD,
  FONT_PX_RANGE,
  SPACING_PERCENT_RANGE,
  saveDensity,
  useInterfaceDensity,
  type InterfaceDensity,
} from '../../utils/interfaceDensity';

const same = (a: InterfaceDensity, b: InterfaceDensity) =>
  a.fontPx === b.fontPx && a.spacingPercent === b.spacingPercent;

/**
 * The interface size of this browser: a base font size and a spacing step,
 * with the standard and the compact look as presets. Stored per browser like
 * the theme; every change redraws the page at once.
 */
export function InterfaceDensityControls() {
  const { t } = useTranslation();
  const density = useInterfaceDensity();
  const fontId = useId();
  const spacingId = useId();

  const presets = [
    { value: DENSITY_STANDARD, label: t('settings.interfaceSizeStandard') },
    { value: DENSITY_COMPACT, label: t('settings.interfaceSizeCompact') },
  ];

  return (
    <div className="space-y-3 pt-2 border-t border-bambu-dark-tertiary">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0">
          <h3 className="text-sm text-white">{t('settings.interfaceSize')}</h3>
          <p className="text-xs text-bambu-gray mt-0.5">{t('settings.interfaceSizeHint')}</p>
        </div>
        <div className="flex gap-1">
          {presets.map(({ value, label }) => {
            const active = same(density, value);
            return (
              <button
                key={label}
                type="button"
                aria-pressed={active}
                onClick={() => saveDensity(value)}
                className={`px-3 py-1 text-xs rounded-lg border transition-colors ${active ? 'border-bambu-green bg-bambu-green/10 text-bambu-green' : 'border-gray-300 dark:border-bambu-dark-tertiary text-gray-500 dark:text-bambu-gray hover:text-gray-900 dark:hover:text-white cursor-pointer'}`}
              >
                {label}
              </button>
            );
          })}
        </div>
      </div>
      <div className="flex flex-wrap gap-4">
        <div>
          <label htmlFor={fontId} className="block text-xs text-bambu-gray mb-1">{t('settings.interfaceFontSize')}</label>
          <NumberInput
            id={fontId}
            className="w-28 px-2 py-1.5 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-sm text-white"
            value={density.fontPx}
            min={FONT_PX_RANGE.min}
            max={FONT_PX_RANGE.max}
            step={FONT_PX_RANGE.step}
            onChange={(fontPx) => saveDensity({ ...density, fontPx })}
          />
        </div>
        <div>
          <label htmlFor={spacingId} className="block text-xs text-bambu-gray mb-1">{t('settings.interfaceSpacing')}</label>
          <NumberInput
            id={spacingId}
            className="w-28 px-2 py-1.5 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-sm text-white"
            value={density.spacingPercent}
            min={SPACING_PERCENT_RANGE.min}
            max={SPACING_PERCENT_RANGE.max}
            step={SPACING_PERCENT_RANGE.step}
            integer
            onChange={(spacingPercent) => saveDensity({ ...density, spacingPercent })}
          />
        </div>
      </div>
    </div>
  );
}
