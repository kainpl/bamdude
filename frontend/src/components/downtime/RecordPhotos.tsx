/**
 * The photos of a downtime record: the frames alerts carried and what a person
 * added. Pictures are `<img>`s, so their URLs carry the media token, and the
 * server checks the RECORD for every one of them. Several files go one request
 * each; a refused one is named with the server's reason and the rest still go.
 */
import { useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from 'react';
import { useMutation } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { ImagePlus, Loader2, Trash2 } from 'lucide-react';
import { api, type DowntimePhoto } from '../../api/client';
import { Button } from '../Button';
import { QueuedImg } from '../QueuedImg';

const CAPTION_MAX_LENGTH = 500;
const ACCEPT = 'image/png,image/jpeg,image/webp';

interface Props {
  recordId: number;
  photos: DowntimePhoto[];
  canEdit: boolean;
  onChanged: () => void;
  onOpen: (photoId: number) => void;
}

interface Refusal {
  name: string;
  message: string;
}

function PhotoCaption({ photo, onSave }: { photo: DowntimePhoto; onSave: (caption: string | null) => void }) {
  const { t } = useTranslation();
  const [draft, setDraft] = useState(photo.caption ?? '');
  const [seen, setSeen] = useState(photo.caption);
  if (seen !== photo.caption) {
    setSeen(photo.caption);
    setDraft(photo.caption ?? '');
  }
  const commit = () => {
    const next = draft.trim() || null;
    if (next !== (photo.caption ?? null)) onSave(next);
  };
  const onKey = (e: ReactKeyboardEvent<HTMLInputElement>) => {
    if (e.key !== 'Enter') return;
    e.preventDefault();
    commit();
  };
  return (
    <input
      type="text"
      value={draft}
      maxLength={CAPTION_MAX_LENGTH}
      onChange={(e) => setDraft(e.target.value)}
      onBlur={commit}
      onKeyDown={onKey}
      aria-label={t('downtime.photos.caption')}
      placeholder={t('downtime.photos.captionPlaceholder')}
      className="w-full rounded border border-transparent bg-transparent px-1 py-0.5 text-xs text-white placeholder-bambu-gray hover:border-bambu-dark-tertiary focus:border-bambu-green focus:outline-none"
    />
  );
}

export function RecordPhotos({ recordId, photos, canEdit, onChanged, onOpen }: Props) {
  const { t } = useTranslation();
  const inputRef = useRef<HTMLInputElement>(null);
  const [progress, setProgress] = useState<{ done: number; total: number } | null>(null);
  const [refusals, setRefusals] = useState<Refusal[]>([]);
  const [confirming, setConfirming] = useState<number | null>(null);

  const labelOf = (photo: DowntimePhoto, index: number) =>
    photo.caption || photo.original_name || t('downtime.photos.unnamed', { n: index + 1 });

  const upload = async (files: File[]) => {
    if (!canEdit || files.length === 0 || progress) return;
    const refused: Refusal[] = [];
    setRefusals([]);
    setProgress({ done: 0, total: files.length });
    for (const [index, file] of files.entries()) {
      try {
        await api.uploadDowntimePhoto(recordId, file);
      } catch (error) {
        refused.push({ name: file.name, message: error instanceof Error ? error.message : t('downtime.photos.uploadFailed') });
      }
      setProgress({ done: index + 1, total: files.length });
    }
    setProgress(null);
    setRefusals(refused);
    onChanged();
  };

  const caption = useMutation({
    mutationFn: ({ id, value }: { id: number; value: string | null }) => api.updateDowntimePhoto(recordId, id, value),
    onSuccess: onChanged,
    onError: (error: Error, { id }) => {
      const index = photos.findIndex((p) => p.id === id);
      setRefusals([{ name: index >= 0 ? labelOf(photos[index], index) : '', message: error.message }]);
    },
  });
  const remove = useMutation({
    mutationFn: (id: number) => api.deleteDowntimePhoto(recordId, id),
    onSuccess: () => {
      setConfirming(null);
      onChanged();
    },
    onError: (error: Error, id) => {
      const index = photos.findIndex((p) => p.id === id);
      setRefusals([
        {
          name: index >= 0 ? labelOf(photos[index], index) : '',
          message: [t('downtime.photos.deleteFailed'), error.message].filter(Boolean).join(' '),
        },
      ]);
    },
  });

  return (
    <section className="space-y-3" data-testid="downtime-photos">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-lg font-semibold text-white">
          {t('downtime.photos.title')}
          {photos.length > 0 && <span className="ml-2 text-sm font-normal text-bambu-gray tabular-nums">{photos.length}</span>}
        </h2>
        {canEdit && (
          <div className="flex items-center gap-2">
            {progress && (
              <span className="inline-flex items-center gap-1.5 text-xs text-bambu-gray" role="status">
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
                {t('downtime.photos.uploading', { done: progress.done, total: progress.total })}
              </span>
            )}
            <input
              ref={inputRef}
              type="file"
              accept={ACCEPT}
              multiple
              className="sr-only"
              tabIndex={-1}
              aria-label={t('downtime.photos.add')}
              onChange={(e) => {
                const chosen = Array.from(e.target.files ?? []);
                e.target.value = '';
                void upload(chosen);
              }}
            />
            <Button variant="secondary" size="sm" onClick={() => inputRef.current?.click()} disabled={progress !== null}>
              <ImagePlus className="h-4 w-4" />
              {t('downtime.photos.add')}
            </Button>
          </div>
        )}
      </div>

      {refusals.length > 0 && (
        <ul role="alert" className="space-y-1 text-sm text-red-700 dark:text-red-400">
          {refusals.map((refusal, index) => (
            <li key={index}>
              {refusal.name && <span className="font-medium">{refusal.name}: </span>}
              {refusal.message}
            </li>
          ))}
        </ul>
      )}

      {photos.length === 0 ? (
        <p className="text-sm text-bambu-gray">{t('downtime.photos.none')}</p>
      ) : (
        <ul className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4">
          {photos.map((photo, index) => {
            const label = labelOf(photo, index);
            return (
              <li key={photo.id} className="min-w-0 space-y-1">
                <div className="relative">
                  <button
                    type="button"
                    onClick={() => onOpen(photo.id)}
                    aria-label={t('downtime.photos.view', { name: label })}
                    className="block aspect-square w-full overflow-hidden rounded-lg bg-bambu-dark focus:outline-none focus-visible:ring-2 focus-visible:ring-bambu-green"
                  >
                    <QueuedImg
                      src={api.getDowntimePhotoThumbnailUrl(recordId, photo.id)}
                      alt={label}
                      draggable={false}
                      className="h-full w-full object-cover"
                    />
                  </button>
                  {canEdit && confirming !== photo.id && (
                    <button
                      type="button"
                      onClick={() => setConfirming(photo.id)}
                      aria-label={t('downtime.photos.delete')}
                      data-hint={t('downtime.photos.delete')}
                      className="absolute right-1 top-1 rounded-md bg-black/60 p-1.5 text-white/90 transition-colors hover:bg-red-600"
                    >
                      <Trash2 className="h-4 w-4" />
                    </button>
                  )}
                </div>
                {canEdit && confirming === photo.id ? (
                  <div className="flex flex-wrap items-center gap-2 text-xs text-white">
                    <span>{t('downtime.photos.confirmDelete')}</span>
                    <Button variant="danger" size="sm" onClick={() => remove.mutate(photo.id)} disabled={remove.isPending}>
                      {t('common.delete')}
                    </Button>
                    <Button variant="secondary" size="sm" onClick={() => setConfirming(null)} disabled={remove.isPending}>
                      {t('common.cancel')}
                    </Button>
                  </div>
                ) : canEdit ? (
                  <PhotoCaption photo={photo} onSave={(value) => caption.mutate({ id: photo.id, value })} />
                ) : (
                  photo.caption && <p className="break-words px-1 text-xs text-bambu-gray">{photo.caption}</p>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
