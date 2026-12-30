import { useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';

import { api, type DrukArmyOrder, type DrukArmyPhoto } from '../../api/client';
import { orderBlockQuery } from './orderBlock';

/** Photos of what was printed for an order, sent to it one by one. One that was refused is named with the
 *  reason and can be sent again; the rest go on. */
export function useBatchUpload(orderId: number, on: { added?: (photo: DrukArmyPhoto) => void; uploading?: (busy: boolean) => void } = {}) {
  const queryClient = useQueryClient();
  const [progress, setProgress] = useState<{ done: number; total: number } | null>(null);
  const [refused, setRefused] = useState<{ file: File; reason: string }[]>([]);
  const upload = async (files: File[]) => {
    if (files.length === 0 || progress) return;
    const { queryKey } = orderBlockQuery(orderId);
    const left: { file: File; reason: string }[] = [];
    setRefused([]);
    on.uploading?.(true);
    for (const [index, file] of files.entries()) {
      setProgress({ done: index + 1, total: files.length });
      try {
        const photo = await api.drukarmyAddPhoto(orderId, file);
        queryClient.setQueryData<DrukArmyOrder | null>(queryKey, (kept) => kept && { ...kept, photos: [...kept.photos, photo] });
        on.added?.(photo);
      } catch (error) {
        left.push({ file, reason: (error as Error).message });
      }
    }
    setProgress(null);
    setRefused(left);
    on.uploading?.(false);
    void queryClient.invalidateQueries({ queryKey });
  };
  return { upload, progress, refused };
}
