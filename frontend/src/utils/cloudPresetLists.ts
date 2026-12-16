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
 * What the server could not move (`references_left_behind`), as warnings for the person; none
 * when everything moved.
 *
 * `database` / `spoolman`: references still name the preset's previous id although a new one
 * exists. `database_lost` / `spoolman_lost`: they name a preset gone with no new id yet, and
 * what comes next is the door's (`door`): the editor's Create saves it again and moves them; a
 * push saves a new copy next time, which they must be pointed at. `not_moved`: a create that
 * could not prove which preset it replaces moved nothing.
 */
export function referencesLeftBehindWarnings(
  t: (key: string) => string,
  places: readonly string[] | undefined,
  door: 'editor' | 'push',
): string[] {
  const warnings: string[] = [];
  if (places?.includes('database')) warnings.push(t('profiles.presets.toast.leftInDatabase'));
  if (places?.includes('spoolman')) warnings.push(t('profiles.presets.toast.leftInSpoolman'));
  if (places?.includes('database_lost')) {
    warnings.push(t(door === 'editor' ? 'profiles.presets.toast.lostInDatabase' : 'profiles.presets.toast.lostCopyInDatabase'));
  }
  if (places?.includes('spoolman_lost')) {
    warnings.push(t(door === 'editor' ? 'profiles.presets.toast.lostInSpoolman' : 'profiles.presets.toast.lostCopyInSpoolman'));
  }
  if (places?.includes('not_moved')) warnings.push(t('profiles.presets.toast.notMoved'));
  return warnings;
}
