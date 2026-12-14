import { useState, useRef, useEffect, useId, useMemo } from 'react';
import { NumberInput } from '../NumberInput';
import { Scale } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { useToast } from '../../contexts/ToastContext';
import { toDateTimeLocalValue } from '../../utils/date';
import { costPerKgFromSpoolPrice, spoolPriceFromCostPerKg } from '../../utils/spoolCost';
import { FILAMENT_EFFECT_OPTIONS } from '../filamentSwatchHelpers';
import { FilamentSwatch } from '../FilamentSwatch';
import type { AdditionalSectionProps } from './types';
import { Select } from '../Select';
import { splitSuggested, brandSuggestedNames } from './utils';
import { GroupHeading } from './GroupHeading';
import { brandAliases as findBrandAliases } from './catalogColors';

const NO_ALIASES: string[] = [];

function SpoolWeightPicker({
  catalog,
  value,
  onChange,
  catalogId,
  onCatalogIdChange,
  brand = '',
  brandAliases = NO_ALIASES,
}: {
  catalog: { id: number; name: string; weight: number }[];
  value: number;
  onChange: (weight: number) => void;
  catalogId: number | null;
  onCatalogIdChange: (id: number | null) => void;
  // Entries named after this brand are listed first (upstream #3619).
  brand?: string;
  // Other names of the brand in the colour catalog, matched like the brand itself.
  brandAliases?: string[];
}) {
  const { t } = useTranslation();
  const [isOpen, setIsOpen] = useState(false);
  const [search, setSearch] = useState('');
  const dropdownRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    const handleClick = (e: MouseEvent) => {
      if (dropdownRef.current && !dropdownRef.current.contains(e.target as Node)) {
        setIsOpen(false);
      }
    };
    document.addEventListener('mousedown', handleClick);
    return () => document.removeEventListener('mousedown', handleClick);
  }, []);

  // When value changes, auto-select if there's only one matching entry or keep selection if it still matches
  useEffect(() => {
    // If no catalog loaded yet, skip matching logic
    if (catalog.length === 0) {
      return;
    }

    const matches = catalog.filter(e => e.weight === value);

    // If currently selected entry still matches the weight, keep it selected
    if (catalogId) {
      const selected = catalog.find(e => e.id === catalogId);
      if (selected && selected.weight === value) {
        return; // Keep current selection
      }
    }

    // If exactly one match, auto-select it
    if (matches.length === 1) {
      onCatalogIdChange(matches[0].id);
    } else if (matches.length === 0) {
      // No matches, clear selection to prevent stale catalog ID
      if (catalogId !== null) {
        onCatalogIdChange(null);
      }
    }
    // If multiple matches, don't auto-select - let user choose
  }, [value, catalog, catalogId, onCatalogIdChange]);

  const filtered = useMemo(() => {
    if (!search) return catalog;
    const s = search.toLowerCase();
    return catalog.filter(e =>
      e.name.toLowerCase().includes(s) ||
      e.weight.toString().includes(s),
    );
  }, [catalog, search]);

  // The empty spools of the chosen brand first; nothing is hidden (upstream #3619).
  const groups = useMemo(
    () => splitSuggested(filtered, brandSuggestedNames(filtered.map(e => e.name), brand, brandAliases), e => e.name),
    [filtered, brand, brandAliases],
  );

  // Find all entries matching the current weight
  const matchingEntries = useMemo(() => {
    return catalog.filter(e => e.weight === value);
  }, [catalog, value]);

  // Display value: show catalog name if selected by ID, otherwise show first match
  const displayValue = useMemo(() => {
    if (isOpen) return search;

    // If a catalog ID is explicitly selected, use that
    if (catalogId) {
      const entry = catalog.find(e => e.id === catalogId);
      if (entry) return entry.name;
    }

    // Otherwise, show the first matching entry as a suggestion
    if (matchingEntries.length > 0) {
      return matchingEntries[0].name;
    }

    // Leave empty if there are no matches
    return '';
  }, [isOpen, search, catalogId, catalog, matchingEntries]);

  const renderEntry = (entry: { id: number; name: string; weight: number }) => (
    <button
      key={entry.id}
      type="button"
      className={`w-full px-3 py-2 text-left text-sm hover:bg-bambu-dark-tertiary flex justify-between items-center ${
        (catalogId ? entry.id === catalogId : entry.weight === value)
          ? 'bg-bambu-green/10 text-bambu-green'
          : 'text-white'
      }`}
      onClick={() => {
        onCatalogIdChange(entry.id);
        onChange(entry.weight);
        setIsOpen(false);
        setSearch('');
      }}
    >
      <span className="truncate">{entry.name}</span>
      <span className="font-mono text-xs text-bambu-gray ml-2 shrink-0">{entry.weight}g</span>
    </button>
  );

  return (
    <div>
      <label className="block text-sm font-medium text-bambu-gray mb-1">
        <span className="flex items-center gap-2">
          <Scale className="w-3.5 h-3.5 text-bambu-gray" />
          {t('inventory.coreWeight')}
        </span>
      </label>
      <div className="flex gap-2 items-center">
        <div className="flex-1 min-w-0 relative" ref={dropdownRef}>
          <input
            ref={inputRef}
            type="text"
            className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm placeholder:text-bambu-gray/50 focus:outline-none focus:border-bambu-green"
            placeholder={t('inventory.searchSpoolWeight')}
            value={displayValue}
            onFocus={() => {
              setIsOpen(true);
              setSearch('');
            }}
            onChange={(e) => {
              setSearch(e.target.value);
              setIsOpen(true);
            }}
          />
          {isOpen && (
            <div className="absolute z-50 w-full mt-1 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg shadow-lg max-h-64 overflow-y-auto">
              {filtered.length === 0 ? (
                <div className="px-3 py-2 text-sm text-bambu-gray">{t('inventory.noResults')}</div>
              ) : (
                <>
                  {groups.top.length > 0 && (
                    <>
                      <GroupHeading label={t('inventory.suggested')} />
                      {groups.top.map(renderEntry)}
                    </>
                  )}
                  {groups.rest.length > 0 && (
                    <>
                      {groups.top.length > 0 && <GroupHeading label={t('inventory.allOptions')} />}
                      {groups.rest.map(renderEntry)}
                    </>
                  )}
                </>
              )}
            </div>
          )}
        </div>
        <div className="flex items-center gap-1 shrink-0">
          <NumberInput
            className="w-16 px-2 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm text-center font-mono focus:outline-none focus:border-bambu-green"
            aria-label={t('inventory.coreWeight')}
            value={value}
            min={0}
            max={2000}
            onChange={onChange}
            integer
          />
          <span className="text-bambu-gray text-sm">g</span>
        </div>
      </div>
    </div>
  );
}

export function AdditionalSection({
  formData,
  updateField,
  spoolCatalog,
  currencySymbol,
  quickAdd = false,
  categories = [],
  materialNumbers = [],
  availableLocations = [],
  onCreateLocation,
  errors = {},
  spoolmanMode = false,
  showLastDried = false,
  weightLocked = false,
  unlockWeight = false,
  onUnlockWeightChange,
  brand,
  catalogColors,
}: AdditionalSectionProps) {
  const { t } = useTranslation();
  // The product lines / manufacturer the catalog knows the brand by (upstream #3619).
  const aliases = useMemo(() => findBrandAliases(catalogColors ?? [], brand), [catalogColors, brand]);
  const { showToast } = useToast();
  const [measuredInput, setMeasuredInput] = useState('');
  const [isMeasuredFocused, setIsMeasuredFocused] = useState(false);
  const [remainingInput, setRemainingInput] = useState('');
  const [isRemainingFocused, setIsRemainingFocused] = useState(false);
  const [newLocationName, setNewLocationName] = useState('');
  const [creatingLocation, setCreatingLocation] = useState(false);

  const materialNumberId = useId();
  const remainingWeight = Math.max(0, formData.label_weight - formData.weight_used);
  // The shared conversion — the same one the server stores a Spoolman price by.
  const perSpoolPrice = spoolPriceFromCostPerKg(formData.cost_per_kg, formData.label_weight);
  const measuredDefault = formData.core_weight + remainingWeight;

  useEffect(() => {
    if (!isMeasuredFocused) {
      setMeasuredInput(String(measuredDefault));
    }
  }, [isMeasuredFocused, measuredDefault]);

  useEffect(() => {
    if (!isRemainingFocused) {
      setRemainingInput(String(remainingWeight));
    }
  }, [isRemainingFocused, remainingWeight]);

  return (
    <div className="space-y-4">
      {/* Empty Spool Weight — in Spoolman mode it is the spool's own
          ``spool_weight``, written only when the operator changes it. */}
      <SpoolWeightPicker
        catalog={spoolCatalog}
        value={formData.core_weight}
        onChange={(weight) => updateField('core_weight', weight)}
        catalogId={formData.core_weight_catalog_id}
        onCatalogIdChange={(id) => updateField('core_weight_catalog_id', id)}
        brand={brand}
        brandAliases={aliases}
      />
      {spoolmanMode && (
        <p className="text-xs text-bambu-gray px-1 -mt-2">{t('inventory.coreWeightSpoolmanHint')}</p>
      )}

      {/* Current Weight (remaining filament) */}
      <div>
        <label className="block text-sm font-medium text-bambu-gray mb-1">{t('inventory.currentWeight')}</label>
        <div className="flex items-center gap-2">
          <div className="relative flex-1">
            <input
              type="number"
              value={remainingInput}
              min={0}
              max={formData.label_weight}
              onFocus={() => setIsRemainingFocused(true)}
              onChange={(e) => {
                setRemainingInput(e.target.value);
              }}
              onBlur={() => {
                setIsRemainingFocused(false);
                const raw = remainingInput.trim();
                const remaining = Number(raw);
                if (!raw || !Number.isFinite(remaining) || remaining < 0 || remaining > formData.label_weight) {
                  setRemainingInput(String(remainingWeight));
                  return;
                }
                const rounded = Math.round(remaining);
                updateField('weight_used', Math.max(0, formData.label_weight - rounded));
                setRemainingInput(String(rounded));
              }}
              className="w-full px-3 py-2 pr-7 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:outline-none focus:border-bambu-green"
            />
            <span className="absolute right-2 top-1/2 -translate-y-1/2 text-xs text-bambu-gray">g</span>
          </div>
          <span className="text-xs text-bambu-gray shrink-0">/ {formData.label_weight}g</span>
        </div>
      </div>

      {/* Measured Weight (empty spool + remaining filament) */}
      <div>
        <label className="block text-sm font-medium text-bambu-gray mb-1">{t('inventory.measuredWeight')}</label>
        <div className="flex items-center gap-2">
          <div className="relative flex-1">
            <input
              type="number"
              value={measuredInput}
              min={0}
              onFocus={() => setIsMeasuredFocused(true)}
              onChange={(e) => {
                setMeasuredInput(e.target.value);
              }}
              onBlur={() => {
                setIsMeasuredFocused(false);
                const raw = measuredInput.trim();
                const measured = Number(raw);
                const minAllowed = formData.core_weight;
                const maxAllowed = formData.core_weight + formData.label_weight;

                if (!raw || !Number.isFinite(measured) || measured < minAllowed || measured > maxAllowed) {
                  showToast(t('inventory.measuredWeightError', { min: minAllowed, max: maxAllowed }), 'error');
                  setMeasuredInput(String(measuredDefault));
                  return;
                }

                const rounded = Math.round(measured);
                const remaining = Math.max(0, Math.min(formData.label_weight, rounded - formData.core_weight));
                updateField('weight_used', Math.max(0, formData.label_weight - remaining));
                setMeasuredInput(String(rounded));
              }}
              className="w-full px-3 py-2 pr-7 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:outline-none focus:border-bambu-green"
            />
            <span className="absolute right-2 top-1/2 -translate-y-1/2 text-xs text-bambu-gray">g</span>
          </div>
          <span className="text-xs text-bambu-gray shrink-0">/ {formData.core_weight + formData.label_weight}g</span>
        </div>
      </div>

      {/* A hand-entered weight is locked against the AMS weight sync; this is the only way out of it. */}
      {weightLocked && onUnlockWeightChange && (
        <div className="rounded-lg border border-bambu-dark-tertiary px-3 py-2">
          <p className="text-xs text-bambu-gray">{t('inventory.weightLockedNote')}</p>
          <label className="mt-2 flex items-start gap-2 text-sm text-white cursor-pointer">
            <input
              type="checkbox"
              checked={unlockWeight}
              onChange={(e) => onUnlockWeightChange(e.target.checked)}
              className="mt-0.5 w-4 h-4 accent-bambu-green flex-shrink-0"
            />
            <span>{t('inventory.unlockWeight')}</span>
          </label>
        </div>
      )}

      {/* Purchase date */}
      <div>
        <label className="block text-sm font-medium text-bambu-gray mb-1">
          {t('inventory.purchaseDate')}
        </label>
        <input
          type="date"
          value={formData.purchase_date}
          onChange={(e) => updateField('purchase_date', e.target.value)}
          className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:outline-none focus:border-bambu-green"
        />
      </div>

      {/* Last dried. Stamped by an AMS drying cycle; set here for a spool
          dried elsewhere. */}
      {showLastDried && (
        <div>
          <label className="block text-sm font-medium text-bambu-gray mb-1" htmlFor="spool-last-dried">
            {t('inventory.lastDried')}
          </label>
          <div className="flex gap-2">
            <input
              id="spool-last-dried"
              type="datetime-local"
              value={formData.last_dried_at}
              onChange={(e) => updateField('last_dried_at', e.target.value)}
              className="flex-1 min-w-0 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:outline-none focus:border-bambu-green"
            />
            <button
              type="button"
              onClick={() => updateField('last_dried_at', toDateTimeLocalValue(new Date()))}
              className="px-3 py-2 text-sm rounded-lg bg-bambu-dark-tertiary text-white hover:bg-bambu-dark-tertiary/70 flex-shrink-0"
            >
              {t('inventory.lastDriedNow')}
            </button>
          </div>
          <p className="text-xs text-bambu-gray mt-1">{t('inventory.lastDriedHelp')}</p>
        </div>
      )}

      {/* Filament diameter */}
      <div>
        <label className="block text-sm font-medium text-bambu-gray mb-1">
          {t('inventory.filamentDiameter')}
        </label>
        <Select
          className="w-full"
          value={formData.filament_diameter || '1.75'}
          onChange={(e) => updateField('filament_diameter', e.target.value)}
        >
          <option value="1.75">1.75 mm</option>
          <option value="2.85">2.85 mm</option>
        </Select>
      </div>

      {/* Material number — the operator's own article code for the filament.
          A new spool of an already-numbered filament gets it by itself, so
          an empty field on a NEW spool means "take the filament's". */}
      <div>
        <label htmlFor={materialNumberId} className="block text-sm font-medium text-bambu-gray mb-1">
          {t('inventory.materialNumber')}
        </label>
        <input
          id={materialNumberId}
          type="text"
          maxLength={64}
          list={`${materialNumberId}-known`}
          disabled={spoolmanMode}
          className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm placeholder:text-bambu-gray/50 focus:outline-none focus:border-bambu-green disabled:opacity-60"
          placeholder={spoolmanMode ? '' : t('inventory.materialNumberPlaceholder')}
          value={formData.material_number ?? ''}
          onChange={(e) => updateField('material_number', e.target.value)}
        />
        <datalist id={`${materialNumberId}-known`}>
          {materialNumbers.map((number) => <option key={number} value={number} />)}
        </datalist>
        <p className="text-xs text-bambu-gray mt-1">
          {t(spoolmanMode ? 'inventory.materialNumberSpoolmanHint' : 'inventory.materialNumberHint')}
        </p>
      </div>

      {/* Lot (bundle position). In quick-add mode an extra "auto-increment"
          checkbox sequences the lot from this starting value across the N
          copies (lot, lot+1, …); unchecked, all copies share this lot. */}
      <div>
        <label className="block text-sm font-medium text-bambu-gray mb-1">
          {t('inventory.lot')}
        </label>
        <input
          type="number"
          value={formData.lot}
          min={1}
          step={1}
          placeholder={t('inventory.lotPlaceholder')}
          onChange={(e) => {
            // 0 is explicitly forbidden — treat as empty (null on save).
            const raw = e.target.value;
            if (raw === '' || raw === '0') {
              updateField('lot', '');
              return;
            }
            const n = parseInt(raw, 10);
            updateField('lot', Number.isFinite(n) && n > 0 ? String(n) : '');
          }}
          className="accent-bambu-green w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:outline-none focus:border-bambu-green"
        />
        {quickAdd && (
          <label className="flex items-center gap-2 cursor-pointer mt-2">
            <input
              type="checkbox"
              checked={formData.auto_increment_lot}
              onChange={(e) => updateField('auto_increment_lot', e.target.checked)}
              className="accent-bambu-green w-4 h-4 rounded border-bambu-dark-tertiary text-bambu-green focus:ring-bambu-green"
            />
            <span className="text-sm text-white">{t('inventory.autoIncrementLots')}</span>
          </label>
        )}
      </div>

      {/* Cost per kg + price per spool (derived) */}
      <div>
        <label className="block text-sm font-medium text-bambu-gray mb-1">{t('inventory.costPerKg', 'Cost per kg')}</label>
        <div className="flex items-center gap-2">
          <div className="relative flex-1">
            <span className="absolute left-3 top-1/2 -translate-y-1/2 text-bambu-gray text-sm pointer-events-none">{currencySymbol}</span>
            <input
              type="number"
              value={formData.cost_per_kg ?? ''}
              min={0}
              step={0.01}
              placeholder="0.00"
              onChange={(e) => {
                const value = e.target.value === '' ? null : parseFloat(e.target.value);
                updateField('cost_per_kg', value);
              }}
              style={{ paddingLeft: `${Math.max(2, currencySymbol.length * 0.6 + 1)}rem` }}
              className="w-full py-2 pr-3 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:outline-none focus:border-bambu-green"
            />
          </div>
          <span className="text-xs text-bambu-gray shrink-0">/kg</span>
        </div>
      </div>

      {/* Price per spool — helper input that writes into ``cost_per_kg``.
          Stored value is still per-kg so downstream usage math doesn't have
          to know the label weight; the UI just converts on input. */}
      <div>
        <label className="block text-sm font-medium text-bambu-gray mb-1">
          {t('inventory.pricePerSpool')}
        </label>
        <div className="flex items-center gap-2">
          <div className="relative flex-1">
            <span className="absolute left-3 top-1/2 -translate-y-1/2 text-bambu-gray text-sm pointer-events-none">{currencySymbol}</span>
            <input
              type="number"
              value={
                perSpoolPrice != null ? Number(perSpoolPrice.toFixed(2)) : ''
              }
              min={0}
              step={0.01}
              placeholder="0.00"
              onChange={(e) => {
                if (e.target.value === '') {
                  updateField('cost_per_kg', null);
                  return;
                }
                const perKg = costPerKgFromSpoolPrice(parseFloat(e.target.value), formData.label_weight);
                if (perKg == null) return;
                updateField('cost_per_kg', Number(perKg.toFixed(4)));
              }}
              style={{ paddingLeft: `${Math.max(2, currencySymbol.length * 0.6 + 1)}rem` }}
              className="w-full py-2 pr-3 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:outline-none focus:border-bambu-green"
            />
          </div>
          <span className="text-xs text-bambu-gray shrink-0">/ {formData.label_weight}g</span>
        </div>
      </div>

      {/* Note */}
      <div>
        <label className="block text-sm font-medium text-bambu-gray mb-1">{t('inventory.note')}</label>
        <textarea
          className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm placeholder:text-bambu-gray/50 focus:outline-none focus:border-bambu-green resize-none min-h-[80px]"
          placeholder={t('inventory.notePlaceholder')}
          value={formData.note}
          onChange={(e) => updateField('note', e.target.value)}
        />
      </div>

      {/* B.8 — Category + low-stock threshold override */}
      <div className="grid grid-cols-2 gap-3">
        <div>
          <label className="block text-sm font-medium text-bambu-gray mb-1">
            {t('inventory.spoolForm.category', 'Category')}
          </label>
          <input
            type="text"
            list="spool-categories"
            maxLength={50}
            placeholder={t('inventory.spoolForm.categoryPlaceholder', 'Production')}
            value={formData.category}
            onChange={(e) => updateField('category', e.target.value)}
            className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm placeholder:text-bambu-gray/50 focus:outline-none focus:border-bambu-green"
          />
          <datalist id="spool-categories">
            {categories.map((c) => (
              <option key={c} value={c} />
            ))}
          </datalist>
        </div>
        <div>
          <label className="block text-sm font-medium text-bambu-gray mb-1">
            {t('inventory.spoolForm.lowStockOverride', 'Low-stock override (%)')}
          </label>
          <input
            type="number"
            min={1}
            max={99}
            step={1}
            placeholder={t('inventory.spoolForm.lowStockOverridePlaceholder', 'Use global')}
            value={formData.low_stock_threshold_pct}
            onChange={(e) => updateField('low_stock_threshold_pct', e.target.value)}
            className={`w-full px-3 py-2 bg-bambu-dark border ${errors.low_stock_threshold_pct ? 'border-red-500' : 'border-bambu-dark-tertiary'} rounded-lg text-white text-sm placeholder:text-bambu-gray/50 focus:outline-none focus:border-bambu-green`}
          />
          {errors.low_stock_threshold_pct && (
            <p className="text-xs text-red-700 dark:text-red-400 mt-1">{errors.low_stock_threshold_pct}</p>
          )}
        </div>
      </div>

      {/* B.1 — Multi-colour gradient stops + effect overlay */}
      <div className="space-y-3">
        <div>
          <label className="block text-sm font-medium text-bambu-gray mb-1">
            {t('inventory.spoolForm.extraColors', 'Extra colour stops')}
          </label>
          <input
            type="text"
            placeholder="RRGGBB,RRGGBB,RRGGBBAA"
            value={formData.extra_colors}
            onChange={(e) => updateField('extra_colors', e.target.value)}
            className={`w-full px-3 py-2 bg-bambu-dark border ${errors.extra_colors ? 'border-red-500' : 'border-bambu-dark-tertiary'} rounded-lg text-white text-sm placeholder:text-bambu-gray/50 focus:outline-none focus:border-bambu-green font-mono`}
          />
          <p className="text-xs text-bambu-gray mt-1">
            {t('inventory.spoolForm.extraColorsHelp', 'Comma-separated 6/8-char hex tokens, up to 8. Empty = solid colour.')}
          </p>
          {errors.extra_colors && (
            <p className="text-xs text-red-700 dark:text-red-400 mt-1">{errors.extra_colors}</p>
          )}
        </div>
        <div>
          <label className="block text-sm font-medium text-bambu-gray mb-1">
            {t('inventory.spoolForm.effectType', 'Visual effect')}
          </label>
          <Select
            className="w-full"
            value={formData.effect_type}
            onChange={(e) => updateField('effect_type', e.target.value)}
          >
            {FILAMENT_EFFECT_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {t(opt.labelKey)}
              </option>
            ))}
          </Select>
        </div>
        {/* Live swatch preview — pins what the chosen colour + stops + effect
         * will actually look like on the inventory card. Dual/Tri-Color show
         * hard-split bars; Multicolor shows a conic wheel; Sparkle / Glow /
         * etc. layer their overlay on top of the colour layer. */}
        <div>
          <label className="block text-sm font-medium text-bambu-gray mb-1">
            {t('inventory.spoolForm.swatchPreview', 'Preview')}
          </label>
          <FilamentSwatch
            rgba={formData.rgba || null}
            extraColors={formData.extra_colors || null}
            effectType={formData.effect_type || null}
            subtype={formData.subtype || null}
            className="w-full h-12"
            shape="square"
          />
        </div>
      </div>

      {/* Storage Location — structured catalog dropdown (upstream #1505). */}
      <div>
        <label className="block text-sm font-medium text-bambu-gray mb-1" htmlFor="spool-storage-location">
          {t('inventory.storageLocation')}
        </label>
        <Select
          className="w-full"
          id="spool-storage-location"
          value={formData.location_id ?? ''}
          onChange={(e) => {
            const raw = e.target.value;
            if (!raw) {
              updateField('location_id', null);
              return;
            }
            updateField('location_id', Number(raw));
          }}
        >
          <option value="">{t('inventory.storageLocationNone')}</option>
          {availableLocations.map((loc) => (
            <option key={loc.id} value={loc.id}>{loc.name}</option>
          ))}
        </Select>
        {onCreateLocation && (
          <div className="mt-2 flex gap-2">
            <input
              type="text"
              maxLength={255}
              className="flex-1 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm placeholder:text-bambu-gray/50 focus:outline-none focus:border-bambu-green"
              placeholder={t('locations.createPlaceholder')}
              value={newLocationName}
              onChange={(e) => setNewLocationName(e.target.value)}
            />
            <button
              type="button"
              className="px-3 py-2 text-sm rounded-lg bg-bambu-dark-tertiary text-white hover:bg-bambu-gray-dark disabled:opacity-50"
              disabled={!newLocationName.trim() || creatingLocation}
              onClick={async () => {
                const trimmed = newLocationName.trim();
                if (!trimmed || !onCreateLocation) return;
                setCreatingLocation(true);
                try {
                  const created = await onCreateLocation(trimmed);
                  if (created) {
                    updateField('location_id', created.id);
                    setNewLocationName('');
                  }
                } finally {
                  setCreatingLocation(false);
                }
              }}
            >
              {t('locations.addShort')}
            </button>
          </div>
        )}
      </div>

      {/* Purchase location — where the spool was bought (distinct from storage). */}
      <div>
        <label className="block text-sm font-medium text-bambu-gray mb-1">{t('inventory.purchaseLocation')}</label>
        <input
          type="text"
          maxLength={255}
          className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm placeholder:text-bambu-gray/50 focus:outline-none focus:border-bambu-green"
          placeholder={t('inventory.purchaseLocationPlaceholder')}
          value={formData.purchase_location ?? ''}
          onChange={(e) => updateField('purchase_location', e.target.value)}
        />
      </div>
    </div>
  );
}
