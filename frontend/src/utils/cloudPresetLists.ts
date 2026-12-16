import type { QueryClient } from '@tanstack/react-query';

/**
 * A Bambu Cloud preset was created, edited, deleted or pushed (upstream #3930).
 *
 * BamDude saves an edit as a new copy under a new id, and the server moves what named
 * the old one. Every list that may still name it is read again: the Profiles list, the
 * Slice dialog's presets and saved slice settings, the spool editors' presets and the
 * loaded-filament filter.
 */
export function refreshCloudPresetLists(queryClient: QueryClient): void {
  for (const queryKey of [
    ['cloudSettings'],
    ['slicerPresets'],
    ['slicer-pipelines'],
    ['filamentPresets'],
    ['slicerLoadedFilaments'],
  ]) {
    void queryClient.invalidateQueries({ queryKey });
  }
}

/**
 * What the server could not move to a renumbered preset's new id (`references_left_behind`:
 * `database`, `spoolman`), as warnings for the person; none when everything moved.
 */
export function referencesLeftBehindWarnings(
  t: (key: string) => string,
  places: readonly string[] | undefined,
): string[] {
  const warnings: string[] = [];
  if (places?.includes('database')) warnings.push(t('profiles.presets.toast.leftInDatabase'));
  if (places?.includes('spoolman')) warnings.push(t('profiles.presets.toast.leftInSpoolman'));
  return warnings;
}
