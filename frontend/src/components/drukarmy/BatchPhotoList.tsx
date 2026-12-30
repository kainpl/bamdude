import { useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { X } from 'lucide-react';

import { api, type DrukArmyPhoto } from '../../api/client';
import { invalidateOrderViews } from '../../utils/queryInvalidation';
import { ConfirmModal } from '../ConfirmModal';
import { PhotoTile } from './PhotoTile';

/** The photos of a parcel, or of none yet; each opens on the whole screen. */
export function BatchPhotoList({ photos, canDelete }: { photos: DrukArmyPhoto[]; canDelete: boolean }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [leaving, setLeaving] = useState<number | null>(null);
  const remove = useMutation({
    mutationFn: (id: number) => api.drukarmyDeletePhoto(id),
    onSuccess: () => setLeaving(null),
    onSettled: () => invalidateOrderViews(queryClient),
  });
  if (photos.length === 0) return null;
  return (
    <>
      <ul className="flex flex-wrap gap-2">
        {photos.map((photo, index) => (
          <PhotoTile key={photo.id} photo={photo} index={index}>
            {(name) =>
              canDelete && photo.removable && (
                <button
                  type="button"
                  onClick={() => { remove.reset(); setLeaving(photo.id); }}
                  aria-label={t('drukarmyShip.deletePhoto', { name })}
                  data-hint={t('common.delete')}
                  className="absolute right-1 top-1 rounded-full bg-black/60 p-1 text-white/90 hover:bg-red-600"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              )
            }
          </PhotoTile>
        ))}
      </ul>
      {leaving !== null && (
        <ConfirmModal
          variant="danger"
          title={t('drukarmyShip.deletePhotoTitle')}
          message={t('drukarmyShip.deletePhotoBody')}
          confirmText={t('common.delete')}
          isLoading={remove.isPending}
          onConfirm={() => remove.mutate(leaving)}
          onCancel={() => setLeaving(null)}
        >
          {remove.error && <p role="alert" className="text-sm text-red-600 dark:text-red-400">{remove.error.message}</p>}
        </ConfirmModal>
      )}
    </>
  );
}
