import { useRef } from 'react';
import { useTranslation } from 'react-i18next';
import { Film, Loader2 } from 'lucide-react';

import type { DrukArmyCheck } from '../../api/client';
import { Button } from '../Button';
import type { VideoUpload } from './useVideoUpload';

// A browser may not know Matroska and QuickTime by their types.
const ACCEPT = 'video/mp4,video/quicktime,video/webm,.mp4,.mov,.webm,.mkv';

/** The button that adds a video, how far it is, and why one did not come. */
export function AddVideo({ video, room }: { video: VideoUpload; room: DrukArmyCheck['videos'] }) {
  const { t } = useTranslation();
  const input = useRef<HTMLInputElement>(null);
  const { upload, stop, percent, refused } = video;
  if (percent !== null) {
    return (
      <div className="flex flex-wrap items-center gap-3">
        <span role="status" className="inline-flex items-center gap-1.5 text-xs text-bambu-gray tabular-nums">
          <Loader2 className="w-3.5 h-3.5 animate-spin" />
          {t('drukarmyCheck.video.uploading', { percent })}
        </span>
        <Button type="button" size="sm" variant="secondary" onClick={stop}>{t('drukarmyCheck.video.stop')}</Button>
      </div>
    );
  }
  return (
    <div className="space-y-2">
      {room === 'yes' ? (
        <>
          <input
            ref={input}
            type="file"
            accept={ACCEPT}
            className="sr-only"
            tabIndex={-1}
            aria-label={t('drukarmyCheck.video.add')}
            onChange={(event) => {
              const file = event.target.files?.[0];
              event.target.value = '';
              if (file) void upload(file);
            }}
          />
          <Button type="button" size="sm" variant="secondary" onClick={() => input.current?.click()}>
            <Film className="w-4 h-4" />
            {t('drukarmyCheck.video.add')}
          </Button>
        </>
      ) : (
        <p className="text-xs text-bambu-gray">{t(`drukarmyCheck.video.${room}`)}</p>
      )}
      {refused && (
        <div role="alert" className="flex flex-wrap items-center gap-3 text-sm text-red-600 dark:text-red-400">
          <p className="min-w-0 break-words">{refused.file.name}: {refused.reason}</p>
          {refused.again && (
            <Button type="button" size="sm" variant="secondary" onClick={() => void upload(refused.file)}>{t('common.retry')}</Button>
          )}
        </div>
      )}
    </div>
  );
}
