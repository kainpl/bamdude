import { useEffect, useId, useRef, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { ChevronLeft, ChevronRight, ChevronUp, ChevronDown, Image, Loader2, Package, Star, Trash2, Upload, X } from 'lucide-react';
import { api } from '../../api/client';
import type { Product, ProductAttachment } from '../../api/client';
import { useToast } from '../../contexts/ToastContext';
import { ActionConfirm } from '../workshop/ActionConfirm';
import { Button } from '../Button';
import { Modal } from '../Modal';
import { invalidateOrderViews } from '../../utils/queryInvalidation';
import { byAttachmentOrder } from './attachmentOrder';

interface ProductGalleryProps {
  product: Product;
  canEdit: boolean;
  /** Inside a dialog that already names it (the product page's «Pictures», WS-13 E9 B06):
   *  no heading of its own, the dialog's title is the name. */
  bare?: boolean;
  /** The product page's cover version — see the cache note below. */
  coverVersion?: string;
}

const TILE_CLASS = 'w-40 h-40 rounded-xl object-contain bg-bambu-dark border border-bambu-dark-tertiary';
const ICON_BUTTON_CLASS =
  'p-1.5 rounded text-bambu-gray hover:text-white hover:bg-bambu-dark-tertiary transition-colors disabled:opacity-50';

/**
 * The product's pictures, and the one of them that is its cover.
 *
 * ⚠️ **The cover has two shapes and they look identical here.** An EXPLICIT
 * cover is `cover_image_filename` — a picked picture or a dedicated upload —
 * and everything else falls back to the first picture by `sort_order`. Only the
 * explicit one can be cleared, so "clear cover" appears only when there is one;
 * offering it over the default would be a button that reports success and
 * changes nothing. `has_cover` is the EFFECTIVE answer and is what decides
 * whether the tile or the placeholder renders — never the column.
 *
 * ⚠️ **Order is data, not a render-time sort.** ↑ / ↓ post the whole ordered
 * list of the category, so the first picture (and therefore the default cover)
 * is something the operator sets rather than something the upload timestamps
 * decide.
 *
 * The lightbox rides the shared shell (`variant="lightbox"`), which owns the
 * ground, the focus and Escape; what stays here is prev / next and the `<img>`.
 */
export function ProductGallery({
  product,
  canEdit,
  bare = false,
  coverVersion,
}: ProductGalleryProps) {
  const { t } = useTranslation();
  const { showToast } = useToast();
  const queryClient = useQueryClient();
  const pictureInput = useRef<HTMLInputElement>(null);
  const coverInput = useRef<HTMLInputElement>(null);
  const [lightbox, setLightbox] = useState<number | null>(null);
  const headingId = useId();

  // ⚠️ The tie-break is the server's, not "whatever order the array arrived
  // in": `sorted_attachments` orders by `(sort_order, filename)`, and two
  // pictures at the same `sort_order` are ordinary — every upload into an empty
  // category starts at 0, and a reorder that names only some of them leaves the
  // rest sharing a rank. Without the second key the star could sit on a
  // different picture than the one `/cover-image` actually serves. The rule is
  // `byAttachmentOrder`, shared with the product page's `DocumentsTab` — two components
  // ordering the same column by different rules is the drift it removes.
  const pictures: ProductAttachment[] = (product.attachments ?? [])
    .filter((attachment) => attachment.category === 'pictures')
    .sort(byAttachmentOrder);

  // ⚠️ The EFFECTIVE cover, by the same rule the server's `effective_cover`
  // uses: the explicit column, else the first picture by `sort_order`. Null
  // here means no picture in this gallery is the cover — either the product has
  // none, or the explicit cover is a DEDICATED upload that deliberately never
  // joined the gallery.
  const coverFilename = product.cover_image_filename ?? pictures[0]?.filename ?? null;

  // The arrow keys step through the pictures while the lightbox is up. Escape
  // is deliberately NOT here: the shell owns it for the topmost modal, and the
  // lightbox is always the topmost one while it is open.
  useEffect(() => {
    if (lightbox === null || pictures.length === 0) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'ArrowRight') setLightbox((i) => (i === null ? null : (i + 1) % pictures.length));
      if (e.key === 'ArrowLeft') setLightbox((i) => (i === null ? null : (i + pictures.length - 1) % pictures.length));
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [lightbox, pictures.length]);

  // Every mutation touches the product row, the catalog cards and the order
  // cards — all three render this cover.
  //
  // ⚠️ **Cache-busting only where the owner asked for it.** `GET /products/{id}/cover-image`
  // answers `Cache-Control: private, no-cache`, which makes the browser revalidate
  // that stable url whenever it LOADS it — a page load, or an `<img>` mounted afresh
  // (a catalog or order card opened later). A re-render does not reload an `<img>`
  // whose `src` did not change, so a cover set here stayed old on screen until a
  // reload (WS-13 E9 Codex review). The owner's F6 (2026-10-03): on the PRODUCT PAGE
  // it shows at once — the page passes `coverVersion` (the product's `updated_at`
  // and its explicit cover) to this gallery and to its visual field. Every other
  // renderer — this gallery in the card dialog, `ProductCard`, `OrderCard` — keeps
  // the bare address and the response's rule.
  const done = () => {
    // ⚠️ One call: the product keys are order views since Ruling 29, and they
    // are wanted here for their own sake as well — the first picture is the
    // implicit cover an order card renders.
    invalidateOrderViews(queryClient);
  };
  const fail = (e: Error) => showToast(e.message, 'error');

  const uploadPicture = useMutation({
    mutationFn: (file: File) => api.uploadProductAttachment(product.id, file, 'pictures'),
    onSuccess: done,
    onError: fail,
  });

  const uploadCover = useMutation({
    mutationFn: (file: File) => api.uploadProductCover(product.id, file),
    onSuccess: done,
    onError: fail,
  });

  const pickCover = useMutation({
    mutationFn: (filename: string) => api.setProductCover(product.id, filename),
    onSuccess: done,
    onError: fail,
  });

  // Clearing the cover and deleting a picture cannot be undone: each asks first, naming
  // what it touches and what stays, and a refusal stays in its dialog (WS-13 E13 E01).
  const [asking, setAsking] = useState<{ kind: 'cover' } | { kind: 'picture'; filename: string; name: string } | null>(
    null,
  );

  const reorder = useMutation({
    mutationFn: (filenames: string[]) => api.reorderProductAttachments(product.id, 'pictures', filenames),
    onSuccess: done,
    onError: fail,
  });

  const move = (index: number, delta: number) => {
    const order = pictures.map((p) => p.filename);
    const target = index + delta;
    if (target < 0 || target >= order.length) return;
    [order[index], order[target]] = [order[target], order[index]];
    reorder.mutate(order);
  };

  const busy =
    uploadPicture.isPending ||
    uploadCover.isPending ||
    pickCover.isPending ||
    reorder.isPending;

  return (
    <section
      className="space-y-3"
      aria-labelledby={bare ? undefined : headingId}
      data-testid="product-gallery"
    >
      <div className="flex items-start justify-between gap-4 flex-wrap">
        <div>
          {!bare && (
            <h2 id={headingId} className="text-lg font-semibold text-white flex items-center gap-2">
              <Image className="w-5 h-5" />
              {t('products.gallery.title')}
            </h2>
          )}
          <p className="text-xs text-bambu-gray">{t('products.gallery.coverHint')}</p>
        </div>

        {canEdit && (
          <div className="flex items-center gap-2 flex-wrap">
            <input
              ref={pictureInput}
              data-testid="gallery-upload-input"
              type="file"
              accept="image/*"
              className="hidden"
              onChange={(e) => {
                const file = e.target.files?.[0];
                if (file) uploadPicture.mutate(file);
                e.target.value = '';
              }}
            />
            <input
              ref={coverInput}
              data-testid="gallery-cover-input"
              type="file"
              accept="image/*"
              className="hidden"
              onChange={(e) => {
                const file = e.target.files?.[0];
                if (file) uploadCover.mutate(file);
                e.target.value = '';
              }}
            />
            <Button type="button" variant="secondary" size="sm" onClick={() => pictureInput.current?.click()} disabled={busy}>
              {uploadPicture.isPending ? <Loader2 className="w-4 h-4 animate-spin" /> : <Upload className="w-4 h-4" />}
              {t('products.gallery.uploadPicture')}
            </Button>
            <Button type="button" variant="secondary" size="sm" onClick={() => coverInput.current?.click()} disabled={busy}>
              {uploadCover.isPending ? <Loader2 className="w-4 h-4 animate-spin" /> : <Star className="w-4 h-4" />}
              {t('products.gallery.uploadCover')}
            </Button>
            {product.cover_image_filename && (
              <Button type="button" variant="secondary" size="sm" onClick={() => setAsking({ kind: 'cover' })} disabled={busy}>
                <X className="w-4 h-4" />
                {t('products.gallery.clearCover')}
              </Button>
            )}
          </div>
        )}
      </div>

      <div className="flex gap-4 flex-wrap items-start">
        {product.has_cover ? (
          <img
            data-testid="product-gallery-cover"
            src={api.getProductCoverImageUrl(product.id, coverVersion)}
            alt={t('products.gallery.cover')}
            className={TILE_CLASS}
          />
        ) : (
          <div
            data-testid="product-cover-placeholder"
            className={`${TILE_CLASS} flex items-center justify-center`}
          >
            <Package className="w-8 h-8 text-bambu-gray" />
          </div>
        )}

        {pictures.length > 0 ? (
          <ul className="flex gap-3 flex-wrap">
            {pictures.map((picture, index) => (
              <li
                key={picture.filename}
                className="w-28 rounded-lg border border-bambu-dark-tertiary bg-bambu-dark-secondary p-1.5 space-y-1"
              >
                <button
                  type="button"
                  data-testid={`gallery-picture-${picture.filename}`}
                  onClick={() => setLightbox(index)}
                  className="block w-full"
                >
                  <img
                    src={api.getProductAttachmentImageUrl(product.id, picture.filename)}
                    alt={picture.original_name}
                    className="w-full h-24 rounded object-contain bg-bambu-dark"
                  />
                </button>
                {canEdit && (
                  <div className="flex items-center justify-between">
                    {/* ⚠️ The picture that IS the cover cannot be set as the
                        cover: the PUT would succeed and change nothing, which
                        is a button that reports success having done no work. It
                        is the EFFECTIVE cover that is marked, so the implicit
                        first picture is starred exactly like a picked one —
                        they are the same thing on screen and in the response. */}
                    <button
                      type="button"
                      className={ICON_BUTTON_CLASS}
                      disabled={busy || coverFilename === picture.filename}
                      aria-label={
                        coverFilename === picture.filename
                          ? `${t('products.gallery.isCover')}: ${picture.original_name}`
                          : `${t('products.gallery.setCover')}: ${picture.original_name}`
                      }
                      data-hint={
                        coverFilename === picture.filename
                          ? t('products.gallery.isCover')
                          : t('products.gallery.setCover')
                      }
                      onClick={() => pickCover.mutate(picture.filename)}
                    >
                      <Star
                        className={`w-3.5 h-3.5 ${
                          coverFilename === picture.filename ? 'text-bambu-green fill-bambu-green' : ''
                        }`}
                      />
                    </button>
                    {index > 0 && (
                      <button
                        type="button"
                        className={ICON_BUTTON_CLASS}
                        disabled={busy}
                        aria-label={`${t('products.gallery.moveUp')}: ${picture.original_name}`}
                        onClick={() => move(index, -1)}
                      >
                        <ChevronUp className="w-3.5 h-3.5" />
                      </button>
                    )}
                    {index < pictures.length - 1 && (
                      <button
                        type="button"
                        className={ICON_BUTTON_CLASS}
                        disabled={busy}
                        aria-label={`${t('products.gallery.moveDown')}: ${picture.original_name}`}
                        onClick={() => move(index, 1)}
                      >
                        <ChevronDown className="w-3.5 h-3.5" />
                      </button>
                    )}
                    <button
                      type="button"
                      className={`${ICON_BUTTON_CLASS} text-status-error`}
                      disabled={busy}
                      aria-label={`${t('products.gallery.removePicture')}: ${picture.original_name}`}
                      onClick={() =>
                        setAsking({ kind: 'picture', filename: picture.filename, name: picture.original_name })
                      }
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                    </button>
                  </div>
                )}
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-sm text-bambu-gray/70 italic self-center">{t('products.gallery.empty')}</p>
        )}
      </div>

      {asking?.kind === 'cover' && (
        <ActionConfirm
          title={t('products.gallery.clearCoverTitle', { name: product.name })}
          body={<p className="text-sm text-bambu-gray">{t('products.gallery.clearCoverBody')}</p>}
          primaryLabel={t('products.gallery.clearCover')}
          danger
          send={async () => {
            await api.deleteProductCover(product.id);
            done();
          }}
          onClose={() => setAsking(null)}
        />
      )}
      {asking?.kind === 'picture' && (
        <ActionConfirm
          title={t('products.gallery.removeTitle', { name: asking.name })}
          body={
            <p className="text-sm text-bambu-gray">
              {t('products.gallery.removeBody', { product: product.name })}
            </p>
          }
          primaryLabel={t('products.gallery.removeConfirm')}
          danger
          send={async () => {
            await api.deleteProductAttachment(product.id, asking.filename);
            done();
          }}
          onClose={() => setAsking(null)}
        />
      )}

      {lightbox !== null && pictures[lightbox] && (
        <Modal variant="lightbox" onClose={() => setLightbox(null)} ariaLabel={t('products.gallery.lightbox')}>
          <button
            type="button"
            aria-label={t('products.gallery.close')}
            className="absolute top-4 right-4 p-2 text-white/70 hover:text-white"
            onClick={() => setLightbox(null)}
          >
            <X className="w-6 h-6" />
          </button>
          {pictures.length > 1 && (
            <button
              type="button"
              aria-label={t('products.gallery.previous')}
              className="absolute left-4 p-2 text-white/70 hover:text-white"
              onClick={(e) => {
                e.stopPropagation();
                setLightbox((i) => (i === null ? null : (i + pictures.length - 1) % pictures.length));
              }}
            >
              <ChevronLeft className="w-8 h-8" />
            </button>
          )}
          <img
            data-testid="gallery-lightbox-image"
            src={api.getProductAttachmentImageUrl(product.id, pictures[lightbox].filename)}
            alt={pictures[lightbox].original_name}
            className="max-h-[85vh] max-w-full rounded-lg"
            onClick={(e) => e.stopPropagation()}
          />
          {pictures.length > 1 && (
            <button
              type="button"
              aria-label={t('products.gallery.next')}
              className="absolute right-4 p-2 text-white/70 hover:text-white"
              onClick={(e) => {
                e.stopPropagation();
                setLightbox((i) => (i === null ? null : (i + 1) % pictures.length));
              }}
            >
              <ChevronRight className="w-8 h-8" />
            </button>
          )}
        </Modal>
      )}
    </section>
  );
}
