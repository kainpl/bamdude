import { useTranslation } from 'react-i18next';
import type { FilamentStockEntry } from '../../api/client';
import { canonicalFilamentType } from '../../utils/amsHelpers';
import { getColorName, resolveSpoolColorName } from '../../utils/colors';
import { formatWeight } from '../../utils/weight';
import { hex6, stockMatching, stockTotals, variantMatches } from '../../utils/filamentStock';
import { Select } from '../Select';

/** A filament loaded on a printer of the job's model (`GET /printers/available-filaments`). */
export interface LoadedFilament {
  type: string;
  color: string;
  tray_info_idx: string;
  tray_sub_brands: string;
}

/** What a suggestion writes into the channel's override (G02 N16, upstream #3590). */
export interface SuggestionPick {
  type: string;
  color: string;
  tray_info_idx: string | null;
  color_name: string | null;
}

interface Suggestion {
  key: string;
  label: string;
  pick: SuggestionPick;
}

interface ChannelSuggestionsProps {
  slotId: number;
  /** The channel's material as it stands: the operator's override, else the file's. */
  type: string;
  loaded: LoadedFilament[];
  /** The inventory's stock, or `null` when it is not listed (setting off, no right, Spoolman mode). */
  stock: FilamentStockEntry[] | null;
  onPick: (pick: SuggestionPick) => void;
}

/**
 * The filaments a channel could be pinned to: those loaded on the job's model now and, with the farm's
 * `filament_override_inventory` on, the inventory's that are not loaded — each with its stock. A pick
 * fills material and colour, pins the colour and keeps the colour's name; the fields stay free.
 */
export function ChannelSuggestions({ slotId, type, loaded, stock, onPick }: ChannelSuggestionsProps) {
  const { t } = useTranslation();
  const canonical = canonicalFilamentType(type);

  const stockHint = (entries: FilamentStockEntry[]) => {
    const totals = stockTotals(entries);
    if (!totals) return null;
    if (totals.count === 0) return t('filamentRouting.stockNone');
    if (totals.grams <= 0) return t('filamentRouting.stockHintCount', { count: totals.count });
    // A spool of unknown weight makes the grams a lower bound, as the shortage check reads them.
    return t(totals.unknown > 0 ? 'filamentRouting.stockHintAtLeast' : 'filamentRouting.stockHint',
      { count: totals.count, weight: formatWeight(totals.grams, t) });
  };
  const label = (filament: string, colour: string, hint: string | null) => hint
    ? t('filamentRouting.suggestOptionStock', { filament, colour, stock: hint })
    : t('filamentRouting.suggestOption', { filament, colour });

  const seen = new Set<string>();
  const loadedSuggestions: Suggestion[] = [];
  for (const filament of loaded) {
    if (canonicalFilamentType(filament.type) !== canonical) continue;
    const name = filament.tray_sub_brands || filament.type;
    const key = `${canonicalFilamentType(filament.type)}|${hex6(filament.color)}|${name.toUpperCase()}`;
    if (seen.has(key)) continue;
    seen.add(key);
    const colourName = getColorName(filament.color, filament.tray_sub_brands, filament.tray_info_idx);
    const hint = stock ? stockHint(stockMatching(stock, filament.type, filament.color, filament.tray_info_idx)) : null;
    loadedSuggestions.push({
      key: `loaded:${key}`,
      label: label(name, colourName, hint),
      // A loaded tray pins type and colour; its variant would narrow the job to that printer's spool.
      pick: { type: filament.type, color: `#${hex6(filament.color)}`, tray_info_idx: null, color_name: colourName },
    });
  }

  const inventorySuggestions: Suggestion[] = [];
  for (const entry of stock ?? []) {
    if (canonicalFilamentType(entry.type) !== canonical) continue;
    const isLoaded = loaded.some(filament => canonicalFilamentType(filament.type) === canonical
      && hex6(filament.color) === hex6(entry.color) && variantMatches(filament.tray_info_idx, entry.tray_info_idx));
    if (isLoaded) continue;
    const name = entry.subtype ? `${entry.type} ${entry.subtype}` : entry.type;
    const colourName = resolveSpoolColorName(entry.color_name || null, entry.rgba)
      ?? getColorName(entry.color, name, entry.tray_info_idx);
    inventorySuggestions.push({
      key: `stock:${canonicalFilamentType(entry.type)}|${hex6(entry.color)}|${entry.tray_info_idx}`,
      label: label(name, colourName, stockHint([entry])),
      pick: { type: entry.type, color: `#${hex6(entry.color)}`, tray_info_idx: entry.tray_info_idx || null, color_name: colourName },
    });
  }

  if (loadedSuggestions.length === 0 && inventorySuggestions.length === 0) return null;
  const all = [...loadedSuggestions, ...inventorySuggestions];
  return (
    <Select size="sm" tone="raised" className="w-full min-w-0" value=""
      aria-label={t('filamentRouting.suggestForChannel', { id: slotId })}
      onChange={event => {
        const chosen = all.find(suggestion => suggestion.key === event.target.value);
        if (chosen) onPick(chosen.pick);
      }}>
      <option value="">{t('filamentRouting.suggest')}</option>
      {loadedSuggestions.length > 0 && <optgroup label={t('filamentRouting.suggestLoaded')}>
        {loadedSuggestions.map(suggestion => <option key={suggestion.key} value={suggestion.key}>{suggestion.label}</option>)}
      </optgroup>}
      {inventorySuggestions.length > 0 && <optgroup label={t('filamentRouting.suggestInventory')}>
        {inventorySuggestions.map(suggestion => <option key={suggestion.key} value={suggestion.key}>{suggestion.label}</option>)}
      </optgroup>}
    </Select>
  );
}
