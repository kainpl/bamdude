import { useState, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';

import { api, type DrukArmyPhoto } from '../../api/client';
import { ImagePreviewModal } from '../ImagePreviewModal';
import { QueuedImg } from '../QueuedImg';
import { VideoTile } from './VideoTile';

/** A photo or a video of a batch as a small picture that opens on the whole screen; `children` lie over it. */
export function PhotoTile({ photo, index, dimmed = false, mark, children }: {
  photo: DrukArmyPhoto;
  /** Its place in the list: the name of a photo without one. */
  index: number;
  dimmed?: boolean;
  /** A word across its foot. */
  mark?: string | null;
  children?: (name: string) => ReactNode;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const { id, video } = photo;
  const name = photo.name || (video ? t('drukarmyCheck.video.unnamed') : t('drukarmyShip.photo', { n: index + 1 }));
  return (
    <li className="relative">
      {video ? (
        <VideoTile id={id} video={video} name={name} dimmed={dimmed} />
      ) : (
        <button
          type="button"
          onClick={() => setOpen(true)}
          aria-label={t('drukarmyShip.openPhoto', { name })}
          className="block h-20 w-20 overflow-hidden rounded-lg bg-bambu-dark focus:outline-none focus-visible:ring-2 focus-visible:ring-bambu-green"
        >
          <QueuedImg
            src={api.drukarmyPhotoUrl(id, true)}
            alt=""
            draggable={false}
            className={`h-full w-full object-cover ${dimmed ? 'opacity-40' : ''}`}
          />
        </button>
      )}
      {mark && (
        <span className="pointer-events-none absolute inset-x-0 bottom-0 rounded-b-lg bg-black/70 px-1 py-0.5 text-center text-[11px] leading-tight text-white/90">
          {mark}
        </span>
      )}
      {children?.(name)}
      {open && <ImagePreviewModal src={api.drukarmyPhotoUrl(id)} title={name} onClose={() => setOpen(false)} />}
    </li>
  );
}
