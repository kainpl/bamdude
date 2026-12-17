import { useEffect, useId, useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useQuery } from '@tanstack/react-query';
import { Layers, Clock, Weight, Box, Loader2, FolderKanban } from 'lucide-react';
import { api, withMediaToken } from '../api/client';
import type { PlateMetadata } from '../types/plates';
import { resolveSpoolColorName } from '../utils/colors';
import { MixedFilamentList } from './MixedFilamentList';
import { formatDuration } from '../utils/date';
import { Button } from './Button';
import { Modal } from './Modal';

interface Props {
  fileId: number;
  /** Open on this plate index rather than the first one (spec 5). */
  initialPlateIndex?: number;
  /** «Add to order…» for the plate on show (WS-13 E13 C01) — given only where the
   *  caller may, on a file the server can plan. */
  onAddToOrder?: (plateIndex: number) => void;
}

/**
 * Per-plate gallery for multi-plate 3MF library files.
 *
 * Layout mirrors ``PrintModal/PlateSelector``: a tall vertical paginator strip
 * on the LEFT (one button per plate, with selection-style highlight for the
 * active one) plus one big card on the RIGHT showing the active plate's
 * thumbnail, name, stats (print time, total weight, instance count) and
 * per-filament breakdown.
 */
// Internal-only — LibraryPlateGalleryModal below is the single consumer
// (kept as a separate component so the modal frame can wrap the gallery
// without forcing every caller to deal with focus/escape handling).
function LibraryPlateGallery({ fileId, initialPlateIndex, onAddToOrder }: Props) {
  const { t } = useTranslation();
  const { data, isLoading } = useQuery({
    queryKey: ['library-file-plates', fileId],
    queryFn: () => api.getLibraryFilePlates(fileId),
    staleTime: 5 * 60_000,
  });

  const plates: PlateMetadata[] = useMemo(() => data?.plates ?? [], [data]);

  const [activeIdx, setActiveIdx] = useState<number | null>(initialPlateIndex ?? null);
  useEffect(() => {
    if (plates.length === 0) return;
    if (activeIdx !== null && plates.find((p) => p.index === activeIdx)) return;
    setActiveIdx(plates[0].index);
  }, [plates, activeIdx]);

  if (isLoading) {
    return (
      <div className="flex items-center justify-center py-8">
        <Loader2 className="w-5 h-5 animate-spin text-bambu-gray" />
      </div>
    );
  }
  if (plates.length === 0) return null;

  const active = plates.find((p) => p.index === activeIdx);

  return (
    <div className="flex gap-2 items-stretch">
      {/* Vertical paginator strip — one button per plate, clicking
          switches the visible card. */}
      <div className="flex flex-col gap-1 flex-shrink-0">
        {plates.map((p) => {
          const isActive = p.index === activeIdx;
          return (
            <button
              key={p.index}
              type="button"
              onClick={() => setActiveIdx(p.index)}
              className={`relative w-10 h-10 rounded-lg border text-xs font-medium transition-colors ${
                isActive
                  ? 'border-bambu-green bg-bambu-green/10 text-bambu-green'
                  : 'border-bambu-dark-tertiary bg-bambu-dark text-bambu-gray hover:border-bambu-gray'
              }`}
              data-hint={p.name || `${t('fileManager.plate')} ${p.index}`}
            >
              {p.index}
            </button>
          );
        })}
      </div>

      {/* Active-plate card — full remaining width. */}
      {active && (
        <div className="flex-1 flex flex-col gap-3 p-3 rounded-lg border border-bambu-dark-tertiary bg-bambu-dark">
          <div className="flex items-start gap-3 h-32">
            {active.has_thumbnail && active.thumbnail_url != null ? (
              <img
                src={withMediaToken(active.thumbnail_url)}
                alt={`${t('fileManager.plate')} ${active.index}`}
                className="w-32 h-32 rounded object-contain bg-bambu-dark-tertiary flex-shrink-0"
              />
            ) : (
              <div className="w-32 h-32 rounded bg-bambu-dark-tertiary flex items-center justify-center flex-shrink-0">
                <Layers className="w-10 h-10 text-bambu-gray" />
              </div>
            )}

            <div className="min-w-0 flex-1 flex flex-col h-full min-h-0">
              <p className="text-sm text-white font-medium truncate mb-1.5">
                {active.name || `${t('fileManager.plate')} ${active.index}`}
                {plates.length > 1 && (
                  <span className="text-bambu-gray ml-1 font-normal">
                    ({active.index}/{plates.length})
                  </span>
                )}
              </p>

              <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-bambu-gray">
                {active.print_time_seconds != null && (
                  <span className="flex items-center gap-1">
                    <Clock className="w-3 h-3" />
                    {formatDuration(active.print_time_seconds)}
                  </span>
                )}
                {active.filament_used_grams != null && (
                  <span className="flex items-center gap-1">
                    <Weight className="w-3 h-3" />
                    {active.filament_used_grams.toFixed(1)} {t('common.gramShort')}
                  </span>
                )}
                {(active.object_count ?? active.objects.length) > 0 && (
                  <span className="flex items-center gap-1">
                    <Box className="w-3 h-3" />
                    {active.object_count ?? active.objects.length}
                  </span>
                )}
              </div>

              {active.objects.length > 0 && (
                <ul className="mt-1.5 text-xs text-bambu-gray/70 space-y-0.5 list-disc list-inside flex-1 min-h-0 overflow-y-auto">
                  {active.objects.map((name, i) => (
                    <li key={`${name}-${i}`} className="truncate">
                      {name}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>

          {active.filaments.length > 0 && (
            <div className="border-t border-bambu-dark-tertiary pt-2 space-y-1">
              {active.filaments.map((f, i) => (
                <div key={f.slot_id ?? i} className="flex items-center gap-2 text-xs">
                  <span
                    className="inline-block w-3 h-3 rounded-sm border border-bambu-dark-tertiary flex-shrink-0"
                    style={{ backgroundColor: f.color || '#888' }}
                  />
                  {f.slot_id != null && (
                    <span className="text-white">
                      {t('fileManager.plateSlot')} {f.slot_id}
                    </span>
                  )}
                  <span className="text-bambu-gray">{f.type}</span>
                  <span className="text-bambu-gray">{resolveSpoolColorName(null, f.color) || f.color}</span>
                  <span className="ml-auto text-bambu-gray">
                    {f.used_grams.toFixed(1)} {t('common.gramShort')}
                  </span>
                </div>
              ))}
            </div>
          )}
          {/* The plate's mixes, apart from its filaments (G01·Н §8). */}
          <MixedFilamentList
            mixes={active.mixed_filaments}
            filaments={active.filaments}
            className="border-t border-bambu-dark-tertiary pt-2"
          />

          {onAddToOrder && (
            <div className="flex justify-end">
              <Button size="sm" variant="secondary" onClick={() => onAddToOrder(active.index)}>
                <FolderKanban className="w-4 h-4" />
                {t('fileManager.addToOrder')}
              </Button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

interface ModalProps {
  fileId: number;
  filename: string;
  onClose: () => void;
  initialPlateIndex?: number;
  onAddToOrder?: (plateIndex: number) => void;
}

/** Full-screen modal wrapping ``LibraryPlateGallery`` for list-mode rows. */
export function LibraryPlateGalleryModal({ fileId, filename, onClose, initialPlateIndex, onAddToOrder }: ModalProps) {
  const { t } = useTranslation();
  const headingId = useId();

  return (
    <Modal
      onClose={onClose}
      labelledBy={headingId}
      header={
        <h3 id={headingId} className="text-sm font-semibold text-white truncate">
          {t('fileManager.plateGallery')}: <span className="font-normal text-bambu-gray">{filename}</span>
        </h3>
      }
      size="3xl"
    >
      <div className="p-4">
        <LibraryPlateGallery fileId={fileId} initialPlateIndex={initialPlateIndex} onAddToOrder={onAddToOrder} />
      </div>
    </Modal>
  );
}
