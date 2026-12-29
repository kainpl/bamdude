import type { FulfilmentState } from '../../api/client';

/** An order no dispatch note or write-off act was made for yet. */
export const NOTHING_SEEN: FulfilmentState['seen'] = {
  issue_id: 0,
  write_off_id: 0,
  issue_code: null,
  issue_units: null,
  write_off_code: null,
};
