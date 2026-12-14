import { useQuery } from '@tanstack/react-query';
import { api } from '../api/client';

/**
 * The active spools an RFID tag could be linked to, for the link chooser
 * (upstream #3658): one server list of every active spool, read through the
 * paged endpoint (the legacy flat list is pinned for old clients). The
 * chooser narrows it to untagged spools of the slot's material
 * (`linkChoices`). Keyed under `inventory-spools`, so every spool write
 * refreshes it.
 */
export function useLinkableSpools(enabled: boolean) {
  return useQuery({
    queryKey: ['inventory-spools', 'rfid-link-choices'],
    queryFn: async () => (await api.getSpoolsPaged({ archived: 'active', page: 1, all: true })).items,
    enabled,
  });
}
