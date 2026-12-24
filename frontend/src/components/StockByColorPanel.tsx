import { X } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import type { ColorStock } from '../utils/inventoryGrouping';
import { formatInventoryWeight } from '../utils/weight';
import { FilamentSwatch } from './FilamentSwatch';

interface StockByColorPanelProps {
  id: string;
  /** Null while the figures load. */
  rows: ColorStock[] | null;
  failed?: boolean;
  onClose: () => void;
}

/** What is left of each material, subtype and color (upstream #3284). */
export function StockByColorPanel({ id, rows, failed = false, onClose }: StockByColorPanelProps) {
  const { t } = useTranslation();
  return (
    <section id={id} aria-labelledby={`${id}-title`} className="bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg p-4">
      <div className="flex items-center justify-between gap-2 mb-3">
        <h2 id={`${id}-title`} className="text-sm font-semibold text-white">{t('inventory.stockByColor.title')}</h2>
        <button
          type="button"
          onClick={onClose}
          aria-label={t('common.close')}
          className="p-1 rounded text-bambu-gray hover:text-white hover:bg-bambu-dark-tertiary transition-colors"
        >
          <X className="w-4 h-4" />
        </button>
      </div>
      {failed ? (
        <p role="alert" className="text-sm text-red-600 dark:text-red-400">{t('inventory.stockByColor.loadFailed')}</p>
      ) : !rows ? (
        <p role="status" className="text-sm text-bambu-gray">{t('common.loading')}</p>
      ) : rows.length === 0 ? (
        <p className="text-sm text-bambu-gray">{t('inventory.stockByColor.empty')}</p>
      ) : (
        <div className="overflow-auto max-h-96">
          <table className="w-full text-sm">
            <thead className="sticky top-0 bg-bambu-dark-secondary">
              <tr className="text-xs text-bambu-gray text-left">
                <th className="py-1.5 pr-4 font-medium">{t('inventory.material')}</th>
                <th className="py-1.5 pr-4 font-medium">{t('inventory.color')}</th>
                <th className="py-1.5 pr-4 font-medium text-right">{t('inventory.stockByColor.spools')}</th>
                <th className="py-1.5 pr-1 font-medium text-right">{t('inventory.stockByColor.remaining')}</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.key} className="border-t border-bambu-dark-tertiary">
                  <td className="py-1.5 pr-4 text-white whitespace-nowrap">
                    {[row.material || t('common.unknown'), row.subtype].filter(Boolean).join(' ')}
                  </td>
                  <td className="py-1.5 pr-4">
                    <span
                      className="inline-flex items-center align-middle gap-2 text-bambu-gray"
                      data-hint={row.brands.length ? t('inventory.stockByColor.brands', { brands: row.brands.join(', ') }) : undefined}
                    >
                      <FilamentSwatch
                        rgba={row.sample.rgba}
                        extraColors={row.sample.extra_colors}
                        effectType={row.sample.effect_type}
                        subtype={row.sample.subtype}
                        className="w-4 h-4 shrink-0"
                      />
                      {row.colorName || '–'}
                    </span>
                  </td>
                  <td className="py-1.5 pr-4 text-right text-bambu-gray tabular-nums">{row.spools}</td>
                  <td className="py-1.5 pr-1 text-right text-white font-medium whitespace-nowrap tabular-nums">
                    {formatInventoryWeight(row.remaining, t, true)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
