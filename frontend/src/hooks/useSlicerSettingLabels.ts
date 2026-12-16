import { useCallback, useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';

import { loadSlicerProcessLabels } from '../lib/slicerProcessData';
import type { SlicerKind } from './useSlicerHealth';

/**
 * Shows a slicer's option text in the reader's language. Ukrainian comes from
 * that slicer's own catalogue and its reviewed supplements; text without an
 * entry, and every other language, stays in the slicer's English. Display
 * only: keys, enum values and what a slice is sent keep the slicer's form,
 * and a catalogue that cannot be loaded never holds up the form.
 */
export function useSlicerSettingLabels(enabled: boolean, slicer: SlicerKind | null) {
  const { i18n } = useTranslation();
  const language = i18n.resolvedLanguage ?? i18n.language;
  const ukrainian = language?.split('-')[0] === 'uk';
  const [catalog, setCatalog] = useState<{ slicer: SlicerKind; entries: Record<string, string> } | null>(null);

  useEffect(() => {
    if (!enabled || !ukrainian || slicer === null) return;
    let cancelled = false;
    loadSlicerProcessLabels(slicer).then(
      (entries) => {
        if (!cancelled) setCatalog({ slicer, entries });
      },
      () => {
        // Display-only labels fall back to the slicer's English.
        if (!cancelled) setCatalog({ slicer, entries: {} });
      },
    );
    return () => {
      cancelled = true;
    };
  }, [enabled, ukrainian, slicer]);

  const entries = catalog !== null && catalog.slicer === slicer ? catalog.entries : null;
  return useCallback((source: string) => (ukrainian ? (entries?.[source] ?? source) : source), [entries, ukrainian]);
}
