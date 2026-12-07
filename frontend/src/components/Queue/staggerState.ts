import { useQuery } from '@tanstack/react-query';
import { api, type StaggerState } from '../../api/client';

/** The staggered start's live state, shared by the strip and the page that lays it out. */
export function useStaggerState(): StaggerState | undefined {
  // Every reader shares one query, so a page that asks whether the strip is shown costs no second request.
  const { data } = useQuery({
    queryKey: ['stagger-state'],
    queryFn: () => api.getStaggerState(),
    refetchInterval: 10_000,
    refetchOnWindowFocus: false,
  });
  return data;
}

/** Whether the strip is drawn for this state — hidden while the stagger is off. */
export function staggerBannerShown(state: StaggerState | null | undefined): boolean {
  return Boolean(state?.enabled);
}
