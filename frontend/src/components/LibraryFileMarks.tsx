/**
 * The small marks a file's card or row carries for what its details hold: the
 * operator's own link, opened apart from the app, and how many photos are
 * attached — which opens the details, where they are — and how many waiting jobs
 * still print the previous version (spec library-file-new-version r3, §5), which
 * opens the wizard that moves them.
 *
 * A mark exists only when there is something behind it — a file without a link,
 * without photos and with no job on its previous version shows nothing.
 */
import { useTranslation } from 'react-i18next';
import { Camera, Globe, History } from 'lucide-react';
import type { VersionLag } from '../api/client';
import { isHttpLink } from '../utils/httpLink';

interface Props {
  file: { external_url?: string | null; photos_count?: number; version_lag?: VersionLag | null };
  /** Open the file's details — what the photo mark does. Without it the count is shown, not clickable. */
  onPhotos?: () => void;
  /** Open the wizard that moves the jobs still on the previous version. Without it the count is shown, not clickable. */
  onVersionLag?: () => void;
  /** `overlay` — a pill over the card's thumbnail; `inline` — beside a row's actions. */
  variant: 'overlay' | 'inline';
}

export function LibraryFileMarks({ file, variant, onPhotos, onVersionLag }: Props) {
  const { t } = useTranslation();
  const photos = file.photos_count ?? 0;
  const link = isHttpLink(file.external_url) ? file.external_url : null;
  const lagging = file.version_lag?.pending_on_previous ?? 0;
  if (!link && photos <= 0 && lagging <= 0) return null;
  const markClass =
    variant === 'overlay'
      ? 'rounded-md bg-bambu-dark/80 backdrop-blur text-bambu-gray hover:text-bambu-green hover:bg-bambu-dark transition-colors flex items-center'
      : 'p-1.5 rounded transition-colors text-bambu-gray hover:text-bambu-green hover:bg-bambu-dark flex items-center';
  const iconClass = variant === 'overlay' ? 'w-5 h-5' : 'w-4 h-4';
  const photosLabel = t('fileDetails.photos.count', { count: photos });
  const lagLabel = t('versionMigration.lag.onPrevious', { count: lagging });
  // Amber, as the badge on the file's details: work that waits for a decision.
  const lagClass = markClass.replace('text-bambu-gray', 'text-amber-600 dark:text-amber-400');
  return (
    <>
      {link && (
        <a
          href={link}
          target="_blank"
          rel="noopener noreferrer"
          onClick={(e) => e.stopPropagation()}
          aria-label={t('fileDetails.openLink')}
          data-hint={link}
          className={markClass}
        >
          <Globe className={iconClass} />
        </a>
      )}
      {photos > 0 &&
        (onPhotos ? (
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              onPhotos();
            }}
            aria-label={photosLabel}
            data-hint={photosLabel}
            className={markClass}
          >
            <Camera className={iconClass} />
            <span className="ml-1 text-xs font-medium tabular-nums">{photos}</span>
          </button>
        ) : (
          <span aria-label={photosLabel} data-hint={photosLabel} className={markClass}>
            <Camera className={iconClass} />
            <span className="ml-1 text-xs font-medium tabular-nums">{photos}</span>
          </span>
        ))}
      {lagging > 0 &&
        (onVersionLag ? (
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              onVersionLag();
            }}
            aria-label={lagLabel}
            data-hint={lagLabel}
            className={lagClass}
          >
            <History className={iconClass} />
            <span className="ml-1 text-xs font-medium tabular-nums">{lagging}</span>
          </button>
        ) : (
          <span aria-label={lagLabel} data-hint={lagLabel} className={lagClass}>
            <History className={iconClass} />
            <span className="ml-1 text-xs font-medium tabular-nums">{lagging}</span>
          </span>
        ))}
    </>
  );
}
