import { useTranslation } from 'react-i18next';

import type { DrukArmyPhoto } from '../../api/client';
import { AddPhotos } from './BatchPhotos';
import { BatchPhotoList } from './BatchPhotoList';
import { useBatchUpload } from './useBatchUpload';

/** The photos that belong to no parcel yet, taken with a phone long before the goods go. */
export function NextPhotos({ orderId, photos, ships, active }: {
  orderId: number;
  photos: DrukArmyPhoto[];
  /** This person may issue the order's goods. */
  ships: boolean;
  active: boolean;
}) {
  const { t } = useTranslation();
  const uploading = useBatchUpload(orderId);
  const adds = ships && active;
  if (!adds && photos.length === 0) return null;
  const title = t('drukarmyShip.nextPhotos');
  return (
    <div role="group" aria-label={title} className="space-y-2">
      <p className="text-sm font-medium text-white">{title}</p>
      <BatchPhotoList photos={photos} canDelete={ships} />
      {adds && <AddPhotos {...uploading} />}
    </div>
  );
}
