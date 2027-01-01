import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Loader2, Play, VideoOff } from 'lucide-react';

import { api, type DrukArmyPhoto } from '../../api/client';
import { formatMediaTime } from '../../utils/date';
import { FilePreviewShell } from '../FilePreviewShell';
import { QueuedImg } from '../QueuedImg';

/** A video of the kit as a small picture that plays on the whole screen. Until it is made there is nothing to play:
 *  what stands in its way is said by {@link VideoNotes}. */
export function VideoTile({ id, video, name, dimmed }: {
  id: number;
  video: NonNullable<DrukArmyPhoto['video']>;
  name: string;
  dimmed: boolean;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  if (video.state !== 'ready') {
    return (
      <div className="flex h-20 w-20 items-center justify-center rounded-lg bg-bambu-dark text-bambu-gray">
        {video.state === 'processing' ? <Loader2 className="h-5 w-5 animate-spin" /> : <VideoOff className="h-5 w-5" />}
      </div>
    );
  }
  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        aria-label={t('drukarmyShip.openPhoto', { name })}
        className="relative block h-20 w-20 overflow-hidden rounded-lg bg-bambu-dark focus:outline-none focus-visible:ring-2 focus-visible:ring-bambu-green"
      >
        <QueuedImg
          src={api.drukarmyPhotoUrl(id, true)}
          alt=""
          draggable={false}
          className={`h-full w-full object-cover ${dimmed ? 'opacity-40' : ''}`}
        />
        <span className="absolute inset-0 flex items-center justify-center">
          <Play className="h-6 w-6 fill-white text-white/90 drop-shadow" />
        </span>
        {video.seconds !== null && (
          <span className="absolute right-1 top-1 rounded bg-black/70 px-1 text-[11px] leading-4 text-white/90 tabular-nums">
            {formatMediaTime(video.seconds)}
          </span>
        )}
      </button>
      {open && (
        <FilePreviewShell title={name} onClose={() => setOpen(false)}>
          <video src={api.drukarmyPhotoUrl(id)} controls autoPlay playsInline className="absolute inset-0 h-full w-full object-contain" />
        </FilePreviewShell>
      )}
    </>
  );
}

/** How far the videos among these files are, and why one was not made. */
export function VideoNotes({ files }: { files: DrukArmyPhoto[] }) {
  const { t } = useTranslation();
  const notes = files.flatMap(({ id, name, video }) => {
    if (video === null || video.state === 'ready') return [];
    if (video.state === 'processing') {
      const { percent } = video;
      return [{ id, failed: false, words: percent === null ? t('drukarmyCheck.video.queued') : t('drukarmyCheck.video.processing', { percent }) }];
    }
    return [{ id, failed: true, words: [name ?? t('drukarmyCheck.video.unnamed'), video.failure].filter(Boolean).join(': ') }];
  });
  if (notes.length === 0) return null;
  return (
    <ul className="space-y-1 text-xs">
      {notes.map(({ id, failed, words }) => (
        <li key={id} className={`break-words tabular-nums ${failed ? 'text-red-600 dark:text-red-400' : 'text-bambu-gray'}`}>{words}</li>
      ))}
    </ul>
  );
}
