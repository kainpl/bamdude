import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api, type SlicerHealth } from '../api/client';
import { isPassing, PASSING_POLL_MS } from '../utils/installedSlicer';

export type SlicerKind = 'orcaslicer' | 'bambu_studio';

/** Which slicer it is, where it runs and whether it can be asked: its standard presets go with these. */
const identity = (health: SlicerHealth) => `${health.source} ${health.url} ${health.version} ${health.healthy}`;

// Same queryKey shape used by the SliceModal's slicer-picker cards and
// the SlicerHealthIndicator visual component, so the React Query cache
// is shared across SettingsPage / SliceModal / SystemInfoPage. Backend
// caches the underlying /health probe for 30 s anyway — this just
// stops the surfaces flickering against each other on first render.
export function useSlicerHealth(slicer: SlicerKind, pollMs?: number, enabled = true) {
  const queryClient = useQueryClient();
  return useQuery({
    queryKey: ['slicerHealth', slicer],
    queryFn: async () => {
      const before = queryClient.getQueryData<SlicerHealth>(['slicerHealth', slicer]);
      const now = await api.getSlicerHealth(slicer);
      // An open Slice dialog read the preset list from the slicer as it was: empty while it was not ready.
      if (before && identity(before) !== identity(now)) void queryClient.invalidateQueries({ queryKey: ['slicerPresets'] });
      return now;
    },
    enabled,
    staleTime: 30_000,
    // An installed slicer that is starting, or whose presets are on their way, is ready soon.
    refetchInterval: (query) => (isPassing(query.state.data?.state) ? PASSING_POLL_MS : pollMs),
    retry: false,
  });
}
