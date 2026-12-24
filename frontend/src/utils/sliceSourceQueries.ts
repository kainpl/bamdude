import type { QueryClient } from '@tanstack/react-query';

/**
 * What the Slice dialog has read of an archive's file: whether there is a model to slice, its plates and their
 * filaments. All of it comes from the source project when there is one, so whoever attaches or removes a file of
 * the archive forgets it (upstream #4065).
 */
export function forgetSliceSource(queryClient: QueryClient, archiveId: number): void {
  for (const queryKey of [
    ['sliceArchiveCapabilities', archiveId],
    ['slicePlates', 'archive', archiveId],
    ['sliceFilamentReqs', 'archive', archiveId],
  ]) {
    void queryClient.invalidateQueries({ queryKey });
  }
}
