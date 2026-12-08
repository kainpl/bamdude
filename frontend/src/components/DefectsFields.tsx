import { useTranslation } from 'react-i18next';
import { NumberInput } from './NumberInput';
import { PackageX } from 'lucide-react';
import type { ArchivePart } from '../api/client';

const FIELD = 'px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none';

interface DefectsFieldsProps {
  /** The print's part rows; empty → one flat counter against `quantity`. */
  parts: ArchivePart[];
  /** Per-part values keyed by row id (absolute). */
  values: Record<number, number>;
  onChange: (partId: number, next: number) => void;
  /** The print's quantity — the flat counter's ceiling. */
  quantity: number;
  flat: number;
  onFlatChange: (next: number) => void;
  /** Smaller type and fields, for a form drawn inline in a list row (the queue's finished print). */
  compact?: boolean;
}

/**
 * The defect counters, shared by the archive editor, the order page's dialog
 * and the printer card's plate-clear block — one form, so scrap is entered
 * the same way everywhere. Per part when the print has rows (each clamped to
 * that part's own quantity), else one flat total clamped to the print's.
 */
export function DefectsFields({ parts, values, onChange, quantity, flat, onFlatChange, compact = false }: DefectsFieldsProps) {
  const { t } = useTranslation();
  const field = compact
    ? 'px-2 py-1 text-sm bg-bambu-dark border border-bambu-dark-tertiary rounded-md text-white focus:border-bambu-green focus:outline-none'
    : FIELD;
  const caption = compact ? 'block text-xs text-bambu-gray mb-1' : 'block text-sm text-bambu-gray mb-1';
  const icon = compact ? 'w-3.5 h-3.5 inline mr-1' : 'w-4 h-4 inline mr-1';
  const help = compact ? 'text-[11px] text-bambu-gray mt-0.5' : 'text-xs text-bambu-gray mt-1';
  const sum = Object.values(values).reduce((acc, n) => acc + n, 0);

  if (parts.length > 0) {
    return (
      <div>
        <label className={caption}>
          <PackageX className={icon} />
          {t('editArchive.partsDefectiveTitle')}
        </label>
        <div className={compact ? 'space-y-1' : 'space-y-2'}>
          {parts.map((part) => (
            <div key={part.id} className={`flex items-center justify-between ${compact ? 'gap-2' : 'gap-3'}`}>
              <span className={`${compact ? 'text-xs' : 'text-sm'} text-white truncate flex-1`} data-hint={part.name}>{part.name}</span>
              <span className="text-xs text-bambu-gray whitespace-nowrap">&times; {part.quantity}</span>
              <NumberInput
                min={0}
                max={part.quantity}
                value={values[part.id] ?? 0}
                onChange={(v) => onChange(part.id, v)}
                integer
                fallback={0}
                data-testid={`part-defective-${part.id}`}
                className={`${compact ? 'w-14' : 'w-20'} ${field}`}
              />
            </div>
          ))}
        </div>
        <p className={compact ? 'text-xs text-white mt-1.5' : 'text-sm text-white mt-2'} data-testid="parts-defective-total">
          {t('editArchive.partsDefectiveTotal')}: {sum}
        </p>
        <p className={help}>{t('editArchive.partsDefectiveHelp')}</p>
      </div>
    );
  }

  return (
    <div>
      <label className={caption}>
        <PackageX className={icon} />
        {t('editArchive.defectiveParts')}
      </label>
      <NumberInput
        min={0}
        max={quantity}
        value={flat}
        onChange={onFlatChange}
        integer
        fallback={0}
        data-testid="defective-count-input"
        className={`${compact ? 'w-20' : 'w-full'} ${field}`}
        placeholder="0"
      />
      <p className={help}>{t('editArchive.defectivePartsHelp')}</p>
    </div>
  );
}
