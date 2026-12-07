import { useQuery } from '@tanstack/react-query';
import { api, type StaggerState } from '../../api/client';

/** The staggered start's live state, shared by the strip and the page that lays it out. */
export function useStaggerState(demoState?: StaggerState | null): StaggerState | null | undefined {
  // A made-up state (the new queue page's demo) is drawn as given and the farm is not asked;
  // ``null`` is the demo still making it up — nothing shown, nothing asked. Every reader shares
  // one query, so a page that asks whether the strip is shown costs no second request.
  const { data: served } = useQuery({
    queryKey: ['stagger-state'],
    queryFn: () => api.getStaggerState(),
    refetchInterval: 10_000,
    refetchOnWindowFocus: false,
    enabled: demoState === undefined,
  });
  return demoState === undefined ? served : demoState;
}

/** Whether the strip is drawn for this state — hidden while the stagger is off. */
export function staggerBannerShown(state: StaggerState | null | undefined): boolean {
  return Boolean(state?.enabled);
}
