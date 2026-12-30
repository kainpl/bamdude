import { useRef } from 'react';
import { useTranslation } from 'react-i18next';
import { ImagePlus, Loader2 } from 'lucide-react';

import { Button } from '../Button';
import { PhotoTile } from './PhotoTile';
import { useBatchUpload } from './useBatchUpload';
import { PHOTOS_MAX, type ReportDraft } from './useReportDraft';

const ACCEPT = 'image/png,image/jpeg,image/webp';

/** The button that adds photos, how far they are, and those that did not come. */
export function AddPhotos({ upload, progress, refused }: ReturnType<typeof useBatchUpload>) {
  const { t } = useTranslation();
  const input = useRef<HTMLInputElement>(null);
  return (
    <div className="space-y-2">
      <input
        ref={input}
        type="file"
        accept={ACCEPT}
        multiple
        className="sr-only"
        tabIndex={-1}
        aria-label={t('drukarmyShip.addPhoto')}
        onChange={(event) => {
          const files = Array.from(event.target.files ?? []);
          event.target.value = '';
          void upload(files);
        }}
      />
      <div className="flex flex-wrap items-center gap-3">
        <Button type="button" size="sm" variant="secondary" onClick={() => input.current?.click()} disabled={progress !== null}>
          <ImagePlus className="w-4 h-4" />
          {t('drukarmyShip.addPhoto')}
        </Button>
        {progress && (
          <span role="status" className="inline-flex items-center gap-1.5 text-xs text-bambu-gray">
            <Loader2 className="w-3.5 h-3.5 animate-spin" />
            {t('drukarmyShip.uploading', progress)}
          </span>
        )}
      </div>
      {refused.length > 0 && (
        <div role="alert" className="flex flex-wrap items-center gap-3 text-sm text-red-600 dark:text-red-400">
          <ul className="min-w-0 break-words">
            {refused.map(({ file, reason }, index) => (
              <li key={index}>{file.name}: {reason}</li>
            ))}
          </ul>
          <Button type="button" size="sm" variant="secondary" onClick={() => void upload(refused.map(({ file }) => file))}>
            {t('common.retry')}
          </Button>
        </div>
      )}
    </div>
  );
}

/** Which photos go with a report: those of the order that no parcel has, and what is added here. */
export function BatchPhotos({ orderId, draft }: { orderId: number; draft: ReportDraft }) {
  const { t } = useTranslation();
  const uploading = useBatchUpload(orderId, { added: ({ id }) => draft.added(id), uploading: draft.setUploading });
  const full = draft.chosen.length >= PHOTOS_MAX;
  return (
    <div role="group" aria-label={t('drukarmyShip.photos')} className="space-y-2 text-sm">
      <p className="text-bambu-gray">{t('drukarmyShip.photos')}</p>
      {draft.photos.length > 0 && (
        <ul className="flex flex-wrap gap-2">
          {draft.photos.map((photo, index) => {
            const checked = draft.chosen.includes(photo.id);
            return (
              <PhotoTile key={photo.id} photo={photo} index={index} dimmed={!checked}>
                {(name) => (
                  <input
                    type="checkbox"
                    className="absolute left-1.5 top-1.5 h-5 w-5 accent-bambu-green"
                    aria-label={name}
                    checked={checked}
                    disabled={!checked && full}
                    onChange={() => draft.toggle(photo.id)}
                  />
                )}
              </PhotoTile>
            );
          })}
        </ul>
      )}
      <AddPhotos {...uploading} />
      {draft.chosen.length === 0 && !draft.uploading && (
        <p className="text-xs text-amber-700 dark:text-amber-400">{t('drukarmyShip.photosNeeded')}</p>
      )}
      {full && draft.photos.length > PHOTOS_MAX && (
        <p className="text-xs text-bambu-gray">{t('drukarmyShip.photosMost', { count: PHOTOS_MAX })}</p>
      )}
    </div>
  );
}
