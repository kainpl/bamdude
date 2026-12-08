/**
 * FamilyPicker — the identity control of the filament family catalog
 * (spec A §5.1): a searchable dropdown over `GET /filament-families`,
 * system families and the user's custom ones alike. The picked value is a
 * bare `filament_id` string ("GFG99" / "P122e532") — the same identity the
 * printer, the K-profiles and Bambu Studio use.
 *
 * Portal pattern mirrors labels/CardSelect: the panel renders into
 * document.body so a scrolling dialog cannot clip it, and it always opens
 * downward from the trigger.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useQuery } from '@tanstack/react-query';
import { ChevronDown, X } from 'lucide-react';
import { api, type FilamentFamily } from '../api/client';
import { useTranslation } from 'react-i18next';

interface FamilyPickerProps {
  value: string | null;
  onChange: (id: string | null, family: FilamentFamily | null) => void;
  disabled?: boolean;
  /** Muted hint shown when no family is linked (e.g. the legacy preset name). */
  legacyHint?: string;
  /** When set, the dropdown grows a "Create new family…" footer row (spec B §4). */
  onCreateNew?: () => void;
}

const PANEL_MAX_PX = 288;
const GAP_PX = 4;
const EDGE_PX = 8;
const MIN_PANEL_PX = 140;

export function FamilyPicker({ value, onChange, disabled, legacyHint, onCreateNew }: FamilyPickerProps) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [debounced, setDebounced] = useState('');
  const trigger = useRef<HTMLButtonElement | null>(null);
  const panel = useRef<HTMLDivElement | null>(null);
  const [box, setBox] = useState<{ left: number; top: number; width: number; maxHeight: number } | null>(null);

  useEffect(() => {
    const handle = setTimeout(() => setDebounced(query), 250);
    return () => clearTimeout(handle);
  }, [query]);

  // Poke the mirror sync once per mount (server-side debounced) so a preset
  // just created in BS/Orca shows up without waiting for the 5-min loop.
  useEffect(() => {
    api.triggerFilamentPresetSync().catch(() => undefined);
  }, []);

  const { data: families } = useQuery({
    queryKey: ['filamentFamilies', debounced],
    queryFn: () => api.getFilamentFamilies(debounced),
    staleTime: 30_000,
  });

  const selected = useMemo(() => {
    if (!value) return null;
    return (families || []).find((f) => f.filament_id === value) || null;
  }, [families, value]);

  // The linked family may not be inside the current search page — resolve its
  // display name through the identity resolver so the trigger NEVER shows a
  // raw id like "GFA00" to the user.
  const { data: resolvedInfo } = useQuery({
    queryKey: ['filamentInfo-family', value],
    queryFn: () => api.getFilamentInfo([value!]),
    enabled: !!value && !selected,
    staleTime: 5 * 60_000,
  });
  const resolvedName = value ? resolvedInfo?.[value]?.name || null : null;

  const measure = useCallback(() => {
    const rect = trigger.current?.getBoundingClientRect();
    if (!rect) return;
    const below = window.innerHeight - rect.bottom - GAP_PX - EDGE_PX;
    setBox({
      left: rect.left,
      top: rect.bottom + GAP_PX,
      width: rect.width,
      maxHeight: Math.max(MIN_PANEL_PX, Math.min(PANEL_MAX_PX, below)),
    });
  }, []);

  useEffect(() => {
    if (!open) return;
    measure();
    const onScroll = () => measure();
    window.addEventListener('resize', onScroll);
    window.addEventListener('scroll', onScroll, true);
    const onDown = (e: MouseEvent) => {
      const target = e.target as Node;
      if (trigger.current?.contains(target) || panel.current?.contains(target)) return;
      setOpen(false);
    };
    document.addEventListener('mousedown', onDown);
    return () => {
      window.removeEventListener('resize', onScroll);
      window.removeEventListener('scroll', onScroll, true);
      document.removeEventListener('mousedown', onDown);
    };
  }, [open, measure]);

  const rows = families || [];
  const canClear = !!(value || legacyHint) && !disabled;

  const list = box ? (
    <div
      ref={panel}
      role="listbox"
      className="fixed z-[100] rounded-lg border border-bambu-dark-tertiary bg-bambu-dark shadow-xl overflow-hidden flex flex-col"
      style={{ left: box.left, top: box.top, width: box.width }}
    >
      <input
        autoFocus
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        placeholder={t('familyPicker.search')}
        className="m-2 px-2 py-1.5 rounded bg-bambu-dark-secondary border border-bambu-dark-tertiary text-sm text-white outline-none"
      />
      <div className="overflow-y-auto" style={{ maxHeight: box.maxHeight }}>
        {rows.length === 0 && <div className="p-3 text-sm text-bambu-gray">{t('familyPicker.empty')}</div>}
        {rows.map((fam) => (
          <button
            key={fam.filament_id}
            type="button"
            role="option"
            aria-selected={fam.filament_id === value}
            onClick={() => {
              onChange(fam.filament_id, fam);
              setOpen(false);
            }}
            className={`w-full text-left px-3 py-2 hover:bg-bambu-dark-tertiary flex flex-col gap-0.5 ${
              fam.filament_id === value ? 'bg-bambu-dark-tertiary' : ''
            }`}
          >
            <span className="text-sm text-white font-medium flex items-center gap-2">
              {fam.alias}
              {fam.origin !== 'system' && (
                <span className="text-[10px] uppercase tracking-wide px-1.5 py-0.5 rounded bg-bambu-green/20 text-bambu-green">
                  {fam.origin === 'cloud_bambu'
                    ? t('familyPicker.customBambu')
                    : fam.origin === 'cloud_orca'
                      ? t('familyPicker.customOrca')
                      : t('familyPicker.custom')}
                </span>
              )}
            </span>
            <span className="text-xs text-bambu-gray">
              {[fam.vendor, fam.filament_type].filter(Boolean).join(' · ')}
            </span>
          </button>
        ))}
      </div>
      {onCreateNew && (
        <button
          type="button"
          className="w-full px-3 py-2 text-left text-sm text-bambu-green hover:bg-bambu-dark-tertiary border-t border-bambu-dark-tertiary"
          onMouseDown={(e) => {
            // mousedown + preventDefault so the search input's blur cannot
            // swallow the click before it lands.
            e.preventDefault();
            setOpen(false);
            onCreateNew();
          }}
        >
          + {t('familyPicker.createNew')}
        </button>
      )}
    </div>
  ) : null;

  return (
    <div className="relative">
      <button
        ref={trigger}
        type="button"
        role="combobox"
        aria-expanded={open}
        disabled={disabled}
        onClick={() => setOpen((o) => !o)}
        className={`relative w-full text-left py-2.5 pl-2.5 ${canClear ? 'pr-14' : 'pr-8'} rounded-lg border border-bambu-dark-tertiary bg-bambu-dark disabled:opacity-50`}
      >
        <span className="block min-w-0">
          {selected ? (
            <>
              <span className="block text-sm text-white truncate">{selected.alias}</span>
              <span className="block text-xs text-bambu-gray truncate">
                {[selected.vendor, selected.filament_type].filter(Boolean).join(' · ')}
              </span>
            </>
          ) : value ? (
            <>
              <span className="block text-sm text-white truncate">{resolvedName || value}</span>
              {resolvedName && <span className="block text-xs text-bambu-gray truncate">{value}</span>}
            </>
          ) : (
            <>
              <span className="block text-sm text-bambu-gray">{t('familyPicker.placeholder')}</span>
              {legacyHint && <span className="block text-xs text-bambu-gray truncate">{legacyHint}</span>}
            </>
          )}
        </span>
        <ChevronDown className="pointer-events-none absolute right-2 top-1/2 -translate-y-1/2 w-4 h-4 text-bambu-gray" />
      </button>
      {canClear && (
        <button
          type="button"
          aria-label={t('familyPicker.clear')}
          data-hint={t('familyPicker.clear')}
          className="absolute right-7 top-1/2 -translate-y-1/2 rounded p-1 text-bambu-gray hover:text-white focus-visible:outline focus-visible:outline-bambu-green"
          onClick={() => {
            onChange(null, null);
            setOpen(false);
          }}
        >
          <X className="w-4 h-4" aria-hidden="true" />
        </button>
      )}
      {open && createPortal(list, document.body)}
    </div>
  );
}
