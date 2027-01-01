import { useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';

import { api, ApiError } from '../../api/client';
import { keepPhoto, orderBlockQuery } from './orderBlock';

/** As the server caps it. */
const MOST_MB = 500;

/** A video of a test print on its way to BamDude: minutes of it over a mobile network, so it says how far it is and
 *  can be stopped. The page and the window over it share one. */
export function useVideoUpload(orderId: number) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [percent, setPercent] = useState<number | null>(null);
  const [refused, setRefused] = useState<{ file: File; reason: string; again: boolean } | null>(null);
  const sending = useRef<AbortController | null>(null);
  const upload = async (file: File) => {
    if (sending.current) return;
    if (file.size > MOST_MB * 1024 ** 2) {
      setRefused({ file, reason: t('drukarmyCheck.video.tooLarge', { most: MOST_MB }), again: false });
      return;
    }
    const { signal } = (sending.current = new AbortController());
    setRefused(null);
    setPercent(0);
    try {
      keepPhoto(queryClient, orderId, await api.drukarmyAddVideo(orderId, file, { onProgress: setPercent, signal }));
    } catch (error) {
      const answered = error instanceof ApiError;
      if (!signal.aborted) {
        setRefused({
          file,
          reason: answered ? error.message : t('drukarmyCheck.video.lost'),
          // What is wrong with the file itself stays wrong.
          again: !answered || error.status >= 500,
        });
      }
    }
    sending.current = null;
    setPercent(null);
    void queryClient.invalidateQueries({ queryKey: orderBlockQuery(orderId).queryKey });
  };
  return { upload, stop: () => sending.current?.abort(), percent, refused, forget: () => setRefused(null) };
}

export type VideoUpload = ReturnType<typeof useVideoUpload>;
