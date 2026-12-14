import { useState, useEffect, useMemo, type CSSProperties } from 'react';
import { Search, Clock, ChevronDown, ChevronUp, ArrowDownAZ, Palette } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import type { ColorSectionProps, CatalogDisplayColor } from './types';
import { matchCatalogColors, allBrandCatalogColors, sortCatalogColors } from './catalogColors';
import type { CatalogColorOrder } from './catalogColors';
import { loadCatalogColorOrder, saveCatalogColorOrder } from './utils';
import { QUICK_COLORS, ALL_COLORS } from './constants';
import { getSwatchStyle } from '../../utils/colors';

export function ColorSection({
  formData,
  updateField,
  recentColors,
  onColorUsed,
  catalogColors,
}: ColorSectionProps) {
  const { t } = useTranslation();
  const [showAllColors, setShowAllColors] = useState(false);
  const [colorSearch, setColorSearch] = useState('');

  // Current rgba in canonical 8-char uppercase form (RRGGBBAA). Used both for
  // preset selection matching and to derive the 6-char hex shown in the native
  // picker / draft input. #1545: alpha is tracked end-to-end so the ``Clear``
  // preset (00000000) stays distinct from black (000000FF).
  const currentRgba = (formData.rgba.replace('#', '') + 'FF').substring(0, 8).toUpperCase();
  const currentHex = currentRgba.substring(0, 6);
  const currentAlpha = currentRgba.substring(6, 8);
  const isTransparent = currentAlpha === '00';

  // Draft state for the manual hex input. Decoupled from ``formData.rgba``
  // so mid-typing values (1–7 chars) don't trigger the immediate auto-pad
  // that used to drop every keystroke past the first (upstream Bambuddy
  // #1407). The draft is committed to ``formData.rgba`` once it reaches 6 or
  // 8 chars, or on blur (where shorter drafts are padded with ``0`` so the
  // backend never sees a malformed rgba — preserves the #1055 invariant).
  // The ``useEffect`` re-syncs the draft whenever an external action (color
  // picker, swatch click, edit-mode load) changes the rgba.
  const [hexDraft, setHexDraft] = useState(isTransparent ? currentRgba : currentHex);
  useEffect(() => {
    setHexDraft(isTransparent ? currentRgba : currentHex);
  }, [currentHex, currentRgba, isTransparent]);

  // Match presets on the full rgba so 'Clear' (00000000) doesn't collide with
  // 'Black' (000000FF). A 6-char preset hex is treated as alpha=FF.
  const isSelected = (hex: string) => {
    const presetRgba = (hex.replace('#', '') + 'FF').substring(0, 8).toUpperCase();
    return currentRgba === presetRgba;
  };

  // Visual style for a swatch button — delegates to the shared helper so the
  // ``Clear`` preset (alpha=00) renders as a checkerboard everywhere the same
  // way instead of vanishing under a transparent backgroundColor (#1545).
  const swatchStyle = (hex: string) => getSwatchStyle(hex);

  const selectColor = (
    hex: string,
    name: string,
    catalogExtras?: { extraColors?: string | null; effectType?: string | null },
  ) => {
    // Store as RRGGBBAA. 6-char presets get alpha=FF appended; 8-char presets
    // (e.g. the ``Clear`` swatch, 00000000) are preserved as-is so the
    // transparency reaches the backend (#1545).
    const cleaned = hex.replace('#', '').toUpperCase();
    const rgba = cleaned.length === 8 ? cleaned : cleaned + 'FF';
    updateField('rgba', rgba);
    updateField('color_name', name);
    // #1340: catalog swatches are complete presets — picking one writes
    // BOTH the gradient and effect from the entry, so a solid catalog
    // preset clears any existing gradient/effect on the spool. Recent
    // colors and the hardcoded-fallback palette stay as plain hex
    // pickers (no ``catalogExtras`` → don't touch the fields), since
    // those swatches aren't full presets.
    if (catalogExtras) {
      updateField('extra_colors', catalogExtras.extraColors ?? '');
      updateField('effect_type', catalogExtras.effectType ?? '');
    }
    onColorUsed({ name, hex });
  };

  // Filter catalog colors by the selected brand + material + subtype (see
  // catalogColors.ts): the brand's product lines count as the brand (upstream
  // #3619), and a "+" subtype keeps the look of the colour it falls back to.
  const matchedCatalogColors = useMemo<CatalogDisplayColor[]>(
    () => matchCatalogColors(catalogColors, formData.brand, formData.material, formData.subtype),
    [catalogColors, formData.brand, formData.material, formData.subtype],
  );

  // "Show all colours" widens the list to every catalog colour of the brand,
  // matching ones first (upstream #3619). Only offered when that adds colours.
  const [showAllCatalog, setShowAllCatalog] = useState(false);
  // Order of the catalog colours, remembered in this browser (upstream #3633).
  const [catalogOrder, setCatalogOrder] = useState<CatalogColorOrder>(loadCatalogColorOrder);
  const chooseCatalogOrder = (order: CatalogColorOrder) => {
    setCatalogOrder(order);
    saveCatalogColorOrder(order);
  };
  const allBrandColors = useMemo<CatalogDisplayColor[]>(
    () => allBrandCatalogColors(catalogColors, formData.brand, matchedCatalogColors),
    [catalogColors, formData.brand, matchedCatalogColors],
  );
  const canShowAllCatalog = allBrandColors.length > matchedCatalogColors.length;
  const showingAllCatalog = showAllCatalog && canShowAllCatalog;
  // The matching colours stay ahead of the brand's other product lines; each
  // block is sorted on its own.
  const visibleCatalogColors = useMemo<CatalogDisplayColor[]>(() => {
    const matched = sortCatalogColors(matchedCatalogColors, catalogOrder);
    if (!showingAllCatalog) return matched;
    return [...matched, ...sortCatalogColors(allBrandColors.slice(matchedCatalogColors.length), catalogOrder)];
  }, [showingAllCatalog, matchedCatalogColors, allBrandColors, catalogOrder]);
  // A new product starts with its own colours again.
  useEffect(() => {
    setShowAllCatalog(false);
  }, [formData.brand, formData.material]);

  const catalogSearchResults = useMemo<CatalogDisplayColor[]>(() => {
    if (!colorSearch) return visibleCatalogColors;
    if (visibleCatalogColors.length === 0) return [];
    const q = colorSearch.toLowerCase();
    const matches = visibleCatalogColors.filter(c =>
      c.name.toLowerCase().includes(q) ||
      (c.manufacturer?.toLowerCase().includes(q) ?? false) ||
      (c.material?.toLowerCase().includes(q) ?? false),
    );
    return matches;
  }, [colorSearch, visibleCatalogColors]);

  // The catalog section shows the matched colours, or all of the brand's when
  // the user asked for them although none matches the material.
  const showCatalogSection = matchedCatalogColors.length > 0 || showingAllCatalog;

  // Fallback hardcoded colors for search/expand
  const filteredFallbackColors = useMemo(() => {
    if (colorSearch) {
      return ALL_COLORS.filter(c =>
        c.name.toLowerCase().includes(colorSearch.toLowerCase()),
      );
    }
    return showAllColors ? ALL_COLORS : QUICK_COLORS;
  }, [colorSearch, showAllColors]);

  return (
    <div className="space-y-3">
      {/* Color preview banner */}
      <div
        className="h-10 rounded-lg border border-bambu-dark-tertiary"
        style={{ backgroundColor: `#${currentHex}` }}
      />

      {/* Recently Used Colors */}
      {recentColors.length > 0 && (
        <div className="flex items-center gap-2">
          <div className="flex items-center gap-1.5 text-xs text-bambu-gray shrink-0">
            <Clock className="w-3 h-3" />
            <span>{t('inventory.recentColors')}</span>
          </div>
          <div className="flex flex-wrap gap-1.5">
            {recentColors.map(color => (
              <ColorSwatch
                key={color.hex}
                label={color.name}
                selected={isSelected(color.hex)}
                style={swatchStyle(color.hex)}
                onClick={() => selectColor(color.hex, color.name)}
              />
            ))}
          </div>
        </div>
      )}

      {/* Color Search */}
      <div className="relative">
        <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-bambu-gray/50 pointer-events-none" />
        <input
          type="text"
          className="w-full pl-9 pr-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm placeholder:text-bambu-gray/50 focus:outline-none focus:border-bambu-green"
          placeholder={t('inventory.searchColors')}
          value={colorSearch}
          onChange={(e) => setColorSearch(e.target.value)}
        />
      </div>

      {/* Color Swatches */}
      {showCatalogSection ? (
        /* Catalog colors matching selected brand/material */
        <div className="space-y-1.5">
          <div className="flex items-center justify-between gap-2 text-xs text-bambu-gray">
            <span>
              {colorSearch
                ? t('inventory.searchResults')
                : showingAllCatalog
                  ? t('inventory.catalogColors.allBrand', { brand: formData.brand.trim() })
                  : `${formData.brand}${formData.material ? ` ${formData.material}` : ''}`}
            </span>
            <div className="flex items-center gap-2 shrink-0">
              <div
                role="group"
                aria-label={t('inventory.catalogColors.sortBy')}
                className="flex items-center rounded border border-bambu-dark-tertiary overflow-hidden"
              >
                {([
                  { order: 'name', Icon: ArrowDownAZ, label: t('inventory.catalogColors.sortByName') },
                  { order: 'color', Icon: Palette, label: t('inventory.catalogColors.sortByColor') },
                ] as const).map(({ order, Icon, label }) => (
                  <button
                    key={order}
                    type="button"
                    onClick={() => chooseCatalogOrder(order)}
                    aria-pressed={catalogOrder === order}
                    aria-label={label}
                    data-hint={label}
                    data-testid={`catalog-color-order-${order}`}
                    className={`flex items-center justify-center w-8 h-8 sm:w-6 sm:h-6 transition-colors ${
                      catalogOrder === order ? 'bg-bambu-green/20 text-bambu-green' : 'hover:text-white'
                    }`}
                  >
                    <Icon className="w-4 h-4 sm:w-3.5 sm:h-3.5" />
                  </button>
                ))}
              </div>
              {!colorSearch && canShowAllCatalog && (
                <button
                  type="button"
                  onClick={() => setShowAllCatalog(!showAllCatalog)}
                  aria-expanded={showingAllCatalog}
                  className="flex items-center gap-1 hover:text-white transition-colors"
                  data-testid="catalog-colors-toggle"
                >
                  {showAllCatalog ? (
                    <>{matchedCatalogColors.length > 0 ? t('inventory.catalogColors.showMatching') : t('inventory.showLess')} <ChevronUp className="w-3 h-3" /></>
                  ) : (
                    <>{t('inventory.catalogColors.showAll')} <ChevronDown className="w-3 h-3" /></>
                  )}
                </button>
              )}
            </div>
          </div>
          <div className="flex flex-wrap gap-1.5">
            {catalogSearchResults.map(color => (
              <ColorSwatch
                key={`${color.hex}-${color.name}-${color.manufacturer ?? ''}-${color.material ?? ''}`}
                label={
                  color.manufacturer && color.material
                    ? `${color.name} (${color.manufacturer} - ${color.material})`
                    : color.manufacturer
                    ? `${color.name} (${color.manufacturer})`
                    : color.name
                }
                selected={isSelected(color.hex)}
                style={swatchStyle(color.hex)}
                onClick={() => selectColor(color.hex, color.name, {
                  extraColors: color.extra_colors ?? null,
                  effectType: color.effect_type ?? null,
                })}
              />
            ))}
            {catalogSearchResults.length === 0 && (
              <p className="text-sm text-bambu-gray py-1">{t('inventory.noColorsFound')}</p>
            )}
          </div>
        </div>
      ) : (
        /* Fallback: hardcoded color palette (no brand/material selected or no catalog matches) */
        <div className="space-y-1.5">
          <div className="flex items-center justify-between text-xs text-bambu-gray">
            <span>{colorSearch ? t('inventory.searchResults') : (showAllColors ? t('inventory.allColors') : t('inventory.commonColors'))}</span>
            {!colorSearch && (
              <span className="flex items-center gap-3">
                {/* No colour matches the material, but the brand has catalog colours (upstream #3619). */}
                {canShowAllCatalog && (
                  <button
                    type="button"
                    onClick={() => setShowAllCatalog(true)}
                    aria-expanded={false}
                    className="flex items-center gap-1 hover:text-white transition-colors"
                    data-testid="catalog-colors-toggle"
                  >
                    {t('inventory.catalogColors.allBrand', { brand: formData.brand.trim() })} <ChevronDown className="w-3 h-3" />
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => setShowAllColors(!showAllColors)}
                  aria-expanded={showAllColors}
                  className="flex items-center gap-1 hover:text-white transition-colors"
                >
                  {showAllColors ? (
                    <>{t('inventory.showLess')} <ChevronUp className="w-3 h-3" /></>
                  ) : (
                    <>{t('inventory.showAll')} <ChevronDown className="w-3 h-3" /></>
                  )}
                </button>
              </span>
            )}
          </div>
          <div className="flex flex-wrap gap-1.5">
            {filteredFallbackColors.map(color => (
              <ColorSwatch
                key={color.hex}
                label={color.name}
                selected={isSelected(color.hex)}
                style={swatchStyle(color.hex)}
                onClick={() => selectColor(color.hex, color.name)}
              />
            ))}
            {filteredFallbackColors.length === 0 && (
              <p className="text-sm text-bambu-gray py-1">{t('inventory.noColorsFound')}</p>
            )}
          </div>
        </div>
      )}

      {/* Manual Color Input */}
      <div className="grid grid-cols-2 gap-3">
        <div>
          <label className="block text-sm font-medium text-bambu-gray mb-1">{t('inventory.colorName')}</label>
          <input
            type="text"
            className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm placeholder:text-bambu-gray/50 focus:outline-none focus:border-bambu-green"
            placeholder={t('inventory.colorNamePlaceholder')}
            value={formData.color_name}
            onChange={(e) => updateField('color_name', e.target.value)}
          />
        </div>
        <div>
          <label className="block text-sm font-medium text-bambu-gray mb-1">{t('inventory.hexColor')}</label>
          <div className="flex gap-2">
            <div className="relative flex-1">
              <span className="absolute left-3 top-1/2 -translate-y-1/2 text-bambu-gray">#</span>
              <input
                type="text"
                className="w-full pl-7 pr-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm font-mono uppercase focus:outline-none focus:border-bambu-green"
                placeholder="RRGGBB"
                value={hexDraft.toUpperCase()}
                onChange={(e) => {
                  // Sanitize: drop ``#``, non-hex chars, uppercase. Accept up
                  // to 8 chars so power users can type an alpha byte (e.g.
                  // ``00000000`` for transparent / ``00FF00FF`` for opaque) —
                  // #1545. The Clear preset button covers the common case; the
                  // input handles arbitrary alphas. Draft holds 0–8 chars; we
                  // commit when the value is a complete 6-char (alpha defaults
                  // to FF) or 8-char hex, preserving the #1055/#1407
                  // invariants.
                  const sanitized = e.target.value
                    .replace('#', '')
                    .replace(/[^0-9A-Fa-f]/g, '')
                    .toUpperCase();
                  const next = sanitized.length > 8 ? sanitized.substring(0, 8) : sanitized;
                  setHexDraft(next);
                  if (next.length === 6) {
                    updateField('rgba', next + 'FF');
                  } else if (next.length === 8) {
                    updateField('rgba', next);
                  }
                }}
                onBlur={() => {
                  // User left the field with a partial value — pad RGB to 6
                  // chars (alpha defaults to FF) and commit so the form state
                  // always carries a valid rgba when submitted. 7-char drafts
                  // (RGB + 1 alpha digit) pad the alpha nibble to 0 to reach a
                  // complete 8-char hex.
                  if (hexDraft.length === 7) {
                    const padded = hexDraft + '0';
                    setHexDraft(padded);
                    updateField('rgba', padded);
                  } else if (hexDraft.length > 0 && hexDraft.length < 6) {
                    const padded = hexDraft.padEnd(6, '0');
                    setHexDraft(padded);
                    updateField('rgba', padded + 'FF');
                  }
                }}
              />
            </div>
            <input
              type="color"
              className="w-11 h-[38px] rounded-lg cursor-pointer border border-bambu-dark-tertiary shrink-0 bg-transparent"
              value={`#${currentHex}`}
              onChange={(e) => {
                const hex = e.target.value.replace('#', '').toUpperCase();
                updateField('rgba', hex + 'FF');
              }}
              aria-label={t('inventory.pickColor')}
              data-hint={t('inventory.pickColor')}
            />
          </div>
        </div>
      </div>
    </div>
  );
}

/** One colour swatch: its name is the themed hint (`data-hint`, never also the
 *  browser's `title`) and the button's accessible name. */
function ColorSwatch({ label, selected, style, onClick }: {
  label: string; selected: boolean; style: CSSProperties; onClick: () => void;
}) {
  return (
    <button
      type="button"
      aria-label={label}
      data-hint={label}
      onClick={onClick}
      className={`w-6 h-6 rounded border-2 transition-all hover:scale-110 ${
        selected ? 'border-bambu-green ring-1 ring-bambu-green/30 scale-110' : 'border-bambu-dark-tertiary'
      }`}
      style={style}
    />
  );
}
