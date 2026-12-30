import { useState, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';

import { api, type DrukArmyPhoto } from '../../api/client';
import { ImagePreviewModal } from '../ImagePreviewModal';
import { QueuedImg } from '../QueuedImg';

/** A photo of a batch as a small picture that opens on the whole screen; `children` lie over it. */
export function PhotoTile({ photo, index, dimmed = false, children }: {
  photo: DrukArmyPhoto;
  /** Its place in the list: the name of a photo without one. */
  index: number;
  dimmed?: boolean;
  children?: (name: string) => ReactNode;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const name = photo.name || t('drukarmyShip.photo', { n: index + 1 });
  return (
    <li className="relative">
      <button
        type="button"
        onClick={() => setOpen(true)}
        aria-label={t('drukarmyShip.openPhoto', { name })}
        className="block h-20 w-20 overflow-hidden rounded-lg bg-bambu-dark focus:outline-none focus-visible:ring-2 focus-visible:ring-bambu-green"
      >
        <QueuedImg
          src={api.drukarmyPhotoUrl(photo.id, true)}
          alt=""
          draggable={false}
          className={`h-full w-full object-cover ${dimmed ? 'opacity-40' : ''}`}
        />
      </button>
      {children?.(name)}
      {open && <ImagePreviewModal src={api.drukarmyPhotoUrl(photo.id)} title={name} onClose={() => setOpen(false)} />}
    </li>
  );
}
