import { useMemo, useState } from 'react';

import type { DrukArmyMethod, DrukArmyPhoto, DrukArmyReportBody } from '../../api/client';

/** As the server caps them. */
export const PHOTOS_MAX = 10;
export const COMMENT_MAX = 1900;

/** What a report starts from; `chosen` null – every photo there is, as many as may go. */
interface Start {
  method: DrukArmyMethod;
  chosen?: number[] | null;
  comment?: string;
}

/** What a dispatch note tells PrintArmy, as a person fills it in: the way, the photos, the comment. A video never
 *  goes with a parcel. */
export function useReportDraft(files: DrukArmyPhoto[], start: Start) {
  const photos = useMemo(() => files.filter(({ video }) => video === null), [files]);
  // Until a person says otherwise it follows what the server answers.
  const [method, setMethod] = useState<DrukArmyMethod | null>(null);
  const [picked, setPicked] = useState<number[] | null>(start.chosen ?? null);
  const [comment, setComment] = useState(start.comment ?? '');
  const [uploading, setUploading] = useState(false);
  const chosen = useMemo(
    () =>
      picked === null
        ? photos.slice(0, PHOTOS_MAX).map(({ id }) => id)
        : picked.filter((id) => photos.some((photo) => photo.id === id)),
    [picked, photos],
  );
  const way = method ?? start.method;
  const body: DrukArmyReportBody = { method: way, photos: chosen, comment: comment.trim() || null };
  return {
    method: way,
    setMethod,
    photos,
    chosen,
    toggle: (id: number) => setPicked(chosen.includes(id) ? chosen.filter((one) => one !== id) : [...chosen, id]),
    /** A photo that has just come goes with the report while there is room for it. */
    added: (id: number) => setPicked((kept) => (kept === null || kept.length >= PHOTOS_MAX ? kept : [...kept, id])),
    comment,
    setComment,
    setUploading,
    uploading,
    ready: chosen.length > 0 && !uploading,
    body,
  };
}

export type ReportDraft = ReturnType<typeof useReportDraft>;
