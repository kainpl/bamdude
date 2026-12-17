import { useCallback, useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';

import { loadSlicerFilamentLabels } from '../lib/slicerFilamentData';
import { loadSlicerProcessLabels } from '../lib/slicerProcessData';
import type { SlicerKind } from './useSlicerHealth';

/**
 * Shows a slicer's option text in the reader's language. Ukrainian comes from
 * that slicer's own catalogue and its reviewed supplements; text without an
 * entry, and every other language, stays in the slicer's English. Display
 * only: keys, enum values and what a slice is sent keep the slicer's form,
 * and a catalogue that cannot be loaded never holds up the form. `tab` names the slicer tab
 * whose catalogue it reads: the process tab's, or the Filament tab's (G01·Н §12).
 */
export function useSlicerSettingLabels(enabled: boolean, slicer: SlicerKind | null, tab: 'process' | 'filament' = 'process') {
  const { i18n } = useTranslation();
  const language = i18n.resolvedLanguage ?? i18n.language;
  const ukrainian = language?.split('-')[0] === 'uk';
  const [catalog, setCatalog] = useState<{ slicer: SlicerKind; tab: string; entries: Record<string, string> } | null>(null);

  useEffect(() => {
    if (!enabled || !ukrainian || slicer === null) return;
    let cancelled = false;
    (tab === 'filament' ? loadSlicerFilamentLabels : loadSlicerProcessLabels)(slicer).then(
      (entries) => {
        if (!cancelled) setCatalog({ slicer, tab, entries });
      },
      () => {
        // Display-only labels fall back to the slicer's English.
        if (!cancelled) setCatalog({ slicer, tab, entries: {} });
      },
    );
    return () => {
      cancelled = true;
    };
  }, [enabled, ukrainian, slicer, tab]);

  const entries = catalog !== null && catalog.slicer === slicer && catalog.tab === tab ? catalog.entries : null;
  return useCallback((source: string) => (ukrainian ? (entries?.[source] ?? source) : source), [entries, ukrainian]);
}
