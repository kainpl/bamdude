import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api } from '../../api/client';
import { invalidateProductCatalog } from '../../utils/queryInvalidation';
import { productMatches, shownSku } from '../../utils/productSearch';
import { selectableProducts } from '../../utils/projects';
import { useBoundIds } from '../../hooks/useBoundIds';
import { useToast } from '../../contexts/ToastContext';

const INPUT_CLASS =
  'w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none';

interface ProductPickerProps {
  value: number | null;
  onChange: (id: number | null) => void;
  disabled?: boolean;
  allowCreate?: boolean;
  /** The search field's id — a label names it and a dialog puts the cursor there. */
  inputId?: string;
  /** `stock` — the stock catalog (WS-13 E13 STK-10): what a stock dialog picks from, readable with
   *  the stock's read alone; nothing is created from it. */
  source?: 'catalog' | 'stock';
  /** A product that is not offered: the one the choice is made for. */
  without?: number;
}

/** Searchable list over the product catalog, with an inline "create product
 *  from this name" affordance when nothing matches (used for adding an order
 *  line or linking a file to a not-yet-catalogued product). */
export function ProductPicker({ value, onChange, disabled, allowCreate, inputId, source = 'catalog', without }: ProductPickerProps) {
  const { t } = useTranslation();
  const { showToast } = useToast();
  const queryClient = useQueryClient();
  const [filter, setFilter] = useState('');

  const fromStock = source === 'stock';
  const { data: catalog } = useQuery({
    queryKey: ['products', {}],
    queryFn: () => api.getProducts({}),
    enabled: !fromStock,
  });
  const { data: stockCatalog } = useQuery({
    queryKey: ['stock-catalog'],
    queryFn: () => api.getStockCatalog(),
    enabled: fromStock,
  });
  const products = fromStock ? stockCatalog : catalog;

  // Whatever this picker ARRIVED bound to stays offered, in the catalog or
  // not — the same rule, from the same hook, as `LinkToProductsModal`. Keying
  // it off the live `value` instead made the offer blink out the moment the
  // catalog query came back with the product retired.
  const keepOffered = useBoundIds(value);
  const bound = selectableProducts(products, keepOffered).filter((p) => p.id !== without);
  const query = filter.trim().toLowerCase();
  // The picker's own flat list, already loaded — matched by name, PR code or any of its SKUs.
  const terms = query ? [query] : [];
  const filtered = bound.filter((p) => productMatches(p, terms));
  const offerCreate = Boolean(allowCreate) && !fromStock && filtered.length === 0 && query.length > 0;

  const createMutation = useMutation({
    mutationFn: (name: string) => api.createProduct({ name }),
    onSuccess: (created) => {
      invalidateProductCatalog(queryClient);
      onChange(created.id);
      setFilter('');
    },
    onError: (e: Error) => showToast(e.message, 'error'),
  });

  return (
    <div>
      <input
        id={inputId}
        type="text"
        value={filter}
        onChange={(e) => setFilter(e.target.value)}
        disabled={disabled}
        placeholder={t('pickers.searchProducts')}
        className={INPUT_CLASS}
      />
      <div className="max-h-48 overflow-auto mt-2 space-y-1">
        {filtered.map((p) => (
          <div key={p.id} className="flex items-center gap-2">
            <button
              type="button"
              disabled={disabled}
              onClick={() => onChange(p.id)}
              className={`flex-1 text-left px-3 py-1.5 rounded-lg text-sm transition-colors ${
                p.id === value
                  ? 'bg-bambu-green/20 text-bambu-green'
                  : 'bg-bambu-dark text-white hover:bg-bambu-dark-tertiary'
              }`}
            >
              {`${p.code} · ${p.name}`}
            </button>
            {/* At most the smaller half of the row: a long SKU wraps rather than squeeze the name. */}
            {shownSku(p, terms) && (
              <span className="max-w-[45%] break-all text-xs text-bambu-gray font-mono">{shownSku(p, terms)}</span>
            )}
            {p.is_active === false && (
              <span className="text-xs text-bambu-gray">{t('pickers.notInCatalog')}</span>
            )}
          </div>
        ))}
        {filtered.length === 0 && !offerCreate && (
          <p className="text-sm text-bambu-gray px-1">{t('pickers.noProduct')}</p>
        )}
        {offerCreate && (
          <div className="px-1 pt-1">
            <p className="text-xs text-bambu-gray mb-1">{t('pickers.newProduct')}</p>
            <button
              type="button"
              onClick={() => createMutation.mutate(filter.trim())}
              disabled={disabled || createMutation.isPending}
              data-hint={t('pickers.newProductName')}
              className="w-full px-3 py-1.5 rounded-lg text-sm bg-bambu-green/20 text-bambu-green hover:bg-bambu-green/30 transition-colors"
            >
              {t('pickers.create')} &quot;{filter.trim()}&quot;
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
