import type { DrukArmyStatus } from '../../api/client';

/** Whose eyes PrintArmy is seen with: another account, or the same one connected anew, is another answer. Null – nobody's. */
export const connectionOf = (status: DrukArmyStatus | undefined): string | null =>
  status?.connected ? status.connected_at ?? 'connected' : null;
