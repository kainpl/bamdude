import { keepPreviousData, useQuery } from '@tanstack/react-query';

import { api, type SliceRequest } from '../../api/client';
import { useSettled, type SlicePlanSource } from '../slice-nozzles/useSlicePlanPreview';

/**
 * The mixes a slice with this body would print, as the slice's own preparation works them out
 * (G01·Н §11, POST …/slice-mixes): per sliced plate the colour on the body's path, the shares after
 * the dialog's edits, Bambu Studio's broken-mix check and the sublayer value. Asked for a file with
 * mixes on any profile and with the file's own settings; `body` null – nothing is asked. The body is
 * asked about once it has stayed the same for a moment; until then the last answer stands.
 */
export function useMixPreview(source: SlicePlanSource, body: SliceRequest | null) {
  const key = body ? JSON.stringify(body) : null;
  const settled = useSettled(key);
  const where = 'libraryFileId' in source ? `library:${source.libraryFileId}` : `archive:${source.archiveId}`;
  return useQuery({
    queryKey: ['sliceMixPreview', where, settled],
    queryFn: () => {
      const sent = JSON.parse(settled as string) as SliceRequest;
      return 'libraryFileId' in source
        ? api.previewLibrarySliceMixes(source.libraryFileId, sent)
        : api.previewArchiveSliceMixes(source.archiveId, sent);
    },
    // Not while the body is moving, and never once it is gone.
    enabled: key !== null && settled === key,
    // The last answer stands until the next one is in.
    placeholderData: keepPreviousData,
    retry: false,
    staleTime: 30_000,
  });
}
