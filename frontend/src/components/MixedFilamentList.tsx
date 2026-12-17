import { useTranslation } from 'react-i18next';

import type { MixedFilament } from '../types/plates';
import { getColorName } from '../utils/colors';
import { mixParts, mixSwatch, type MixSourceFilament } from '../utils/mixedFilaments';

interface MixedFilamentListProps {
  /** The plate's mixes (`mixed_filaments`); nothing renders without one. */
  mixes: MixedFilament[] | null | undefined;
  /** The plate's filaments, which name the components' colours. */
  filaments: MixSourceFilament[] | null | undefined;
  className?: string;
}

/**
 * A plate's mixed filaments, listed under its filaments and apart from them (G01·Н §8): a
 * swatch, the components with their colours and shares – a gradient's from the bottom to the
 * top – and no tray to choose, since a mix prints from its components' trays.
 */
export function MixedFilamentList({ mixes, filaments, className }: MixedFilamentListProps) {
  const { t } = useTranslation();
  if (!mixes || mixes.length === 0) return null;
  return (
    <div data-testid="mixed-filament-list" className={`space-y-1 ${className ?? ''}`}>
      {mixes.map((mix) => {
        const gradient = mix.gradient != null;
        const parts = mixParts(mix, filaments).map((part) => {
          const type = filaments?.find((filament) => filament.slot_id === part.slot)?.type;
          const name = part.colour
            ? getColorName(part.colour, type)
            : t('mixedFilaments.filament', { slot: part.slot });
          if (part.bottom != null && part.top != null) {
            return t('mixedFilaments.componentGradient', { name, bottom: part.bottom, top: part.top });
          }
          return part.share != null ? t('mixedFilaments.component', { name, share: part.share }) : name;
        });
        return (
          <div
            key={mix.slot}
            data-testid="mixed-filament-row"
            className="flex items-center gap-2 text-xs min-w-0"
            data-hint={t('mixedFilaments.noTray')}
          >
            <span
              data-testid="mixed-filament-swatch"
              className="inline-block w-3 h-3 rounded-sm border border-bambu-dark-tertiary flex-shrink-0"
              style={{ background: mixSwatch(mix, filaments) }}
            />
            <span className="text-white shrink-0">{t('mixedFilaments.label', { slot: mix.slot })}</span>
            {mix.type && <span className="text-bambu-gray shrink-0">{mix.type}</span>}
            <span className="text-bambu-gray truncate min-w-0">{parts.join(' · ')}</span>
            {gradient && (
              <span className="text-bambu-gray shrink-0 whitespace-nowrap">{t('mixedFilaments.bottomToTop')}</span>
            )}
          </div>
        );
      })}
    </div>
  );
}
