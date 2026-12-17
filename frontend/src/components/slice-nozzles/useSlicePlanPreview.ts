import { useEffect, useState } from 'react';
import { keepPreviousData, useQuery } from '@tanstack/react-query';

import { api, type SliceRequest } from '../../api/client';

export type SlicePlanSource = { libraryFileId: number } | { archiveId: number };

/** How long the body must stay still before the plan is asked about it. */
const SETTLE_MS = 400;

/** `value` once it has stayed the same for a moment; until then the one before (the mix preview's too). */
export function useSettled(value: string | null): string | null {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), SETTLE_MS);
    return () => clearTimeout(timer);
  }, [value]);
  return settled;
}

/**
 * What a slice with this body would send about the printers' nozzles, as the plan itself works it
 * out (G01·П1 §11, POST …/slice-plan). `body` null – nothing is asked (the file's own settings, or
 * a selection not complete yet). The body is asked about once it has stayed the same for a moment;
 * until then the last answer stands.
 */
export function useSlicePlanPreview(source: SlicePlanSource, body: SliceRequest | null) {
  const key = body ? JSON.stringify(body) : null;
  const settled = useSettled(key);
  const where = 'libraryFileId' in source ? `library:${source.libraryFileId}` : `archive:${source.archiveId}`;
  return useQuery({
    queryKey: ['slicePlanPreview', where, settled],
    queryFn: () => {
      const sent = JSON.parse(settled as string) as SliceRequest;
      return 'libraryFileId' in source
        ? api.previewLibrarySlicePlan(source.libraryFileId, sent)
        : api.previewArchiveSlicePlan(source.archiveId, sent);
    },
    // Not while the body is moving, and never once it is gone.
    enabled: key !== null && settled === key,
    // The last answer stands until the next one is in.
    placeholderData: keepPreviousData,
    retry: false,
    staleTime: 30_000,
  });
}
