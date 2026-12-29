import { useTranslation } from 'react-i18next';
import { AlertTriangle } from 'lucide-react';
import type { AppSettings, Printer } from '../../api/client';

interface Props {
  settings: Pick<Partial<AppSettings>, 'stagger_wait_for_bed' | 'stagger_interval_minutes'>;
  printers: Printer[];
}

/**
 * Without the wait for the bed and without an interval a place is free again the moment its print
 * begins, with the bed still cold: the limit then only spreads the starts over seconds.
 */
export function StaggerHoldWarning({ settings, printers }: Props) {
  const { t } = useTranslation();
  if ((settings.stagger_wait_for_bed ?? true) || (settings.stagger_interval_minutes ?? 5) > 0) return null;
  // A printer's own interval beats the farm's.
  if (printers.length > 0 && printers.every((printer) => printer.stagger_interval_minutes > 0)) return null;
  return (
    <p className="flex items-start gap-1.5 text-xs text-amber-700 dark:text-amber-400">
      <AlertTriangle className="w-3.5 h-3.5 mt-px shrink-0" aria-hidden />
      <span>{t('settings.staggerNothingHolds')}</span>
    </p>
  );
}
