import { useQuery } from '@tanstack/react-query';
import { api } from '../api/client';
import { isPassing, PASSING_POLL_MS } from '../utils/installedSlicer';

export type SlicerKind = 'orcaslicer' | 'bambu_studio';

// Same queryKey shape used by the SliceModal's slicer-picker cards and
// the SlicerHealthIndicator visual component, so the React Query cache
// is shared across SettingsPage / SliceModal / SystemInfoPage. Backend
// caches the underlying /health probe for 30 s anyway — this just
// stops the surfaces flickering against each other on first render.
export function useSlicerHealth(slicer: SlicerKind, pollMs?: number, enabled = true) {
  return useQuery({
    queryKey: ['slicerHealth', slicer],
    queryFn: () => api.getSlicerHealth(slicer),
    enabled,
    staleTime: 30_000,
    // An installed slicer that is starting, or whose presets are on their way, is ready soon.
    refetchInterval: (query) => (isPassing(query.state.data?.state) ? PASSING_POLL_MS : pollMs),
    retry: false,
  });
}
