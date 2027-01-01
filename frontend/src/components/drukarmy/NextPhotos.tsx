import { useTranslation } from 'react-i18next';

import type { DrukArmyOrder } from '../../api/client';
import { AddVideo } from './AddVideo';
import { AddPhotos } from './BatchPhotos';
import { BatchPhotoList } from './BatchPhotoList';
import { isBeingChecked } from './orderBlock';
import { useBatchUpload } from './useBatchUpload';
import type { VideoUpload } from './useVideoUpload';

/** The photos that belong to no parcel and no test print yet, taken with a phone long before they go. While the
 *  quality check is not passed they are of the test print, and a video may be among them. */
export function NextPhotos({ orderId, block, video, canEdit, active }: {
  orderId: number;
  block: DrukArmyOrder;
  video: VideoUpload;
  canEdit: boolean;
  active: boolean;
}) {
  const { t } = useTranslation();
  const uploading = useBatchUpload(orderId);
  const adds = canEdit && active;
  const { check, photos } = block;
  if (!adds && photos.length === 0) return null;
  const checked = isBeingChecked(check);
  const title = t(checked ? 'drukarmyCheck.files' : 'drukarmyShip.nextPhotos');
  return (
    <div role="group" aria-label={title} className="space-y-2">
      <p className="text-sm font-medium text-white">{title}</p>
      <BatchPhotoList photos={photos} canDelete={canEdit} />
      {adds && (
        <div className="flex flex-wrap items-start gap-x-4 gap-y-2">
          <AddPhotos {...uploading} />
          {checked && <AddVideo video={video} room={check.videos} />}
        </div>
      )}
    </div>
  );
}
