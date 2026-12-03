import { useCallback, useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';

/** The Ukrainian catalog is generated from Orca's translations and the local overrides. */
export function useSlicerSettingLabels(enabled = true) {
  const { i18n } = useTranslation();
  const language = i18n.resolvedLanguage ?? i18n.language;
  const ukrainian = language?.split('-')[0] === 'uk';
  const [catalog, setCatalog] = useState<Record<string, string>>({});

  useEffect(() => {
    if (!enabled || !ukrainian) return;
    let cancelled = false;
    import('../data/slicer/process-uk.json').then(({ default: translations }) => {
      if (!cancelled) setCatalog(translations);
    }).catch(() => {
      // Display-only labels fall back to the source catalog.
      if (!cancelled) setCatalog({});
    });
    return () => { cancelled = true; };
  }, [enabled, ukrainian]);

  return useCallback((source: string) => ukrainian ? (catalog[source] ?? source) : source, [catalog, ukrainian]);
}
