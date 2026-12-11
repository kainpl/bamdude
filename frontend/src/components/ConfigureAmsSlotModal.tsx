import { useState, useMemo, useEffect, useId, useRef } from 'react';
import { slotKOptionPrefix } from '../utils/kprofileHotend';
import { useQuery, useMutation } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Loader2, Settings2, CheckCircle2, RotateCcw } from 'lucide-react';
import { api } from '../api/client';
import { getSwatchStyle } from '../utils/colors';
import { unitName } from '../utils/trayIds';
import { useAuth } from '../contexts/AuthContext';
import type { KProfile } from '../api/client';
import { isMatchingCalibration, nozzleFlowFromId } from './spool-form/utils';
import { Button } from './Button';
import { ConfirmModal } from './ConfirmModal';
import { ConfigureSlotNotice } from './ConfigureSlotNotice';
import { Modal } from './Modal';
import { Select } from './Select';

interface SlotInfo {
  amsId: number;
  trayId: number;
  trayCount: number;
  trayType?: string;
  trayColor?: string;
  traySubBrands?: string;
  trayInfoIdx?: string;
  extruderId?: number;
  caliIdx?: number | null;
  savedPresetId?: string;
}

// The unit's short name — AMS-A, HT-A, AMS-3H, AMS-3P — from the one home (utils/trayIds).
// A regular AMS whatever it listed: the unit id decides, never the tray count.
// eslint-disable-next-line @typescript-eslint/no-unused-vars -- kept so the call sites need not change
function getAmsLabel(amsId: number, _trayCount?: number): string {
  // External spool
  if (amsId === 255) return 'External';
  return unitName(amsId);
}

interface ConfigureAmsSlotModalProps {
  isOpen: boolean;
  onClose: () => void;
  printerId: number;
  slotInfo: SlotInfo;
  nozzleDiameter?: string;
  // Flow type of the nozzle this slot feeds (see resolveSlotNozzleFlow);
  // undefined when the printer does not report one.
  nozzleFlow?: string;
  printerModel?: string;
  // A job is on the printer: Reset Slot would clear the filament it feeds from.
  printerBusy?: boolean;
  onSuccess?: () => void;
  fullScreen?: boolean;
}


// Common color name to hex mapping
const COLOR_NAME_MAP: Record<string, string> = {
  // Basic colors
  'white': 'FFFFFF',
  'black': '000000',
  'red': 'FF0000',
  'green': '00FF00',
  'blue': '0000FF',
  'yellow': 'FFFF00',
  'cyan': '00FFFF',
  'magenta': 'FF00FF',
  'orange': 'FFA500',
  'purple': '800080',
  'pink': 'FFC0CB',
  'brown': '8B4513',
  'gray': '808080',
  'grey': '808080',
  // Filament-specific colors
  'jade white': 'FFFEF2',
  'ivory': 'FFFFF0',
  'beige': 'F5F5DC',
  'cream': 'FFFDD0',
  'silver': 'C0C0C0',
  'gold': 'FFD700',
  'bronze': 'CD7F32',
  'copper': 'B87333',
  'navy': '000080',
  'teal': '008080',
  'olive': '808000',
  'maroon': '800000',
  'coral': 'FF7F50',
  'salmon': 'FA8072',
  'lime': '32CD32',
  'mint': '98FF98',
  'forest green': '228B22',
  'sky blue': '87CEEB',
  'royal blue': '4169E1',
  'turquoise': '40E0D0',
  'lavender': 'E6E6FA',
  'violet': 'EE82EE',
  'plum': 'DDA0DD',
  'tan': 'D2B48C',
  'chocolate': 'D2691E',
  'charcoal': '36454F',
  'slate': '708090',
  'transparent': '000000', // Will need special handling
  'natural': 'F5F5DC',
  'wood': 'DEB887',
};

// Quick-select color presets (common filament colors)
// Basic colors shown by default
const QUICK_COLORS_BASIC = [
  { name: 'White', hex: 'FFFFFF' },
  { name: 'Black', hex: '000000' },
  { name: 'Red', hex: 'FF0000' },
  { name: 'Blue', hex: '0000FF' },
  { name: 'Green', hex: '00AA00' },
  { name: 'Yellow', hex: 'FFFF00' },
  { name: 'Orange', hex: 'FFA500' },
  { name: 'Gray', hex: '808080' },
];

// Extended colors shown when expanded
const QUICK_COLORS_EXTENDED = [
  { name: 'Cyan', hex: '00FFFF' },
  { name: 'Magenta', hex: 'FF00FF' },
  { name: 'Purple', hex: '800080' },
  { name: 'Pink', hex: 'FFC0CB' },
  { name: 'Brown', hex: '8B4513' },
  { name: 'Beige', hex: 'F5F5DC' },
  { name: 'Navy', hex: '000080' },
  { name: 'Teal', hex: '008080' },
  { name: 'Lime', hex: '32CD32' },
  { name: 'Gold', hex: 'FFD700' },
  { name: 'Silver', hex: 'C0C0C0' },
  { name: 'Maroon', hex: '800000' },
  { name: 'Olive', hex: '808000' },
  { name: 'Coral', hex: 'FF7F50' },
  { name: 'Salmon', hex: 'FA8072' },
  { name: 'Turquoise', hex: '40E0D0' },
  { name: 'Violet', hex: 'EE82EE' },
  { name: 'Indigo', hex: '4B0082' },
  { name: 'Chocolate', hex: 'D2691E' },
  { name: 'Tan', hex: 'D2B48C' },
  { name: 'Slate', hex: '708090' },
  { name: 'Charcoal', hex: '36454F' },
  { name: 'Ivory', hex: 'FFFFF0' },
  { name: 'Cream', hex: 'FFFDD0' },
];

// Try to convert color name to hex
function colorNameToHex(name: string): string | null {
  const normalized = name.toLowerCase().trim();
  return COLOR_NAME_MAP[normalized] || null;
}

export function ConfigureAmsSlotModal({
  isOpen,
  onClose,
  printerId,
  slotInfo,
  nozzleDiameter = '0.4',
  nozzleFlow,
  onSuccess,
  printerBusy,
  fullScreen,
}: ConfigureAmsSlotModalProps) {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const headingId = useId();
  const [selectedPresetId, setSelectedPresetId] = useState<string>('');

  // Poke the cloud preset mirror once per open (server-side debounced) so a
  // preset created in BS/Orca moments ago is already resolvable (spec A §3).
  useEffect(() => {
    if (isOpen) api.triggerFilamentPresetSync().catch(() => undefined);
  }, [isOpen]);
  const [selectedKProfile, setSelectedKProfile] = useState<KProfile | null>(null);
  // The selection as of THIS render, for the Configure mutation to read at
  // execute time (upstream 5dd7bd21). React Query hands a mutation its options
  // from an effect, so a click landing between a commit and that effect runs
  // the previous render's mutationFn — one that captured the selection before
  // the K-profile query resolved, and sent cali_idx -1 while the dialog showed
  // the calibrated profile. Written during render: an effect would inherit the
  // very flush ordering this exists to escape.
  const selectedKProfileRef = useRef<KProfile | null>(null);
  selectedKProfileRef.current = selectedKProfile;
  const [colorHex, setColorHex] = useState<string>(''); // Just the 6-char hex, no alpha
  const [colorInput, setColorInput] = useState<string>(''); // User's text input (name or hex)
  const [searchQuery, setSearchQuery] = useState('');
  const [showSuccess, setShowSuccess] = useState(false);
  // What the server says did NOT reach the printer (codes, worded here).
  const [configureWarnings, setConfigureWarnings] = useState<string[]>([]);
  const [showExtendedColors, setShowExtendedColors] = useState(false);
  const scrolledToRef = useRef<string>('');

  // Fetch cloud settings (gracefully handle 401 when logged out)
  // Orca Cloud filament profiles, same shape as Bambu Cloud's. Each query
  // is independent — the picker degrades gracefully if Orca Cloud isn't
  // connected (no entries surface, no error banner because we don't want
  // to nag users who deliberately only use Bambu Cloud).
  // Fetch local presets
  // Fetch built-in filament names (static fallback)
  // Fetch K profiles
  // Only distinct colours for this exact family, not every inventory spool.
  const { data: familyColors } = useQuery({
    queryKey: ['inventory-spools', 'family-colors', selectedPresetId],
    queryFn: () => api.getSpoolFamilyColors(selectedPresetId!),
    enabled: isOpen && !!selectedPresetId && hasPermission('inventory:read'),
    staleTime: 30_000,
  });
  const { data: catalogColors = [], isError: catalogColorsFailed } = useQuery({
    queryKey: ['color-catalog', 'family', selectedPresetId],
    queryFn: () => api.getFilamentFamilyCatalogColors(selectedPresetId!),
    enabled: isOpen && !!selectedPresetId && hasPermission('inventory:read'),
    staleTime: 30_000,
  });

  // The family catalog IS the source list now (spec A §5.5): official
  // families + the user's custom ones, one identity, no per-source tiers.
  const { data: familiesData, isLoading: familiesLoading } = useQuery({
    queryKey: ['filamentFamilies', searchQuery],
    queryFn: () => api.getFilamentFamilies(searchQuery),
    enabled: isOpen,
    staleTime: 30_000,
  });

  // A table the printer did not answer for is an ERROR, not an empty list
  // (upstream 080d866fb). No retry: the server already asked the printer three
  // times, and the dialog says the read failed instead of spinning for a minute.
  const { data: kprofilesData, isLoading: kprofilesLoading, isError: kprofilesUnread } = useQuery({
    queryKey: ['kprofiles', printerId, nozzleDiameter],
    queryFn: () => api.getKProfiles(printerId, nozzleDiameter),
    enabled: isOpen && !!printerId,
    retry: false,
  });
  // Read at execute time for the same reason as the K selection below.
  const kprofilesUnreadRef = useRef(false);
  kprofilesUnreadRef.current = kprofilesUnread;

  // Fetch color catalog
  // Canonical Bambu printer-model registry ("Bambu Lab X1 Carbon" → "X1C").
  // Drives the @-suffix long-form matcher and the body-scan in
  // extractPresetModel, plus the reverse short-code → long-name lookup that
  // builds this slot's full printer-preset name for the local-preset
  // ``compatible_printers`` filter (#1623). Long staleTime: the registry only
  // changes across backend releases.
  // Configure slot mutation — ONE identity path (spec A §5.2): the family id
  // goes out as tray_info_idx and the backend's slot-assignment builder
  // resolves the versioned setting_id, temps and type from the catalog.
  const configureMutation = useMutation({
    mutationFn: async () => {
      if (!selectedPresetId) throw new Error(t('configureAmsSlot.noFamilySelected'));
      const fam = (familiesData || []).find(f => f.filament_id === selectedPresetId);
      // The K value and the profile's ids travel in the same payload and had
      // the same exposure, so they read the ref too.
      const kProfile = selectedKProfileRef.current;
      // With the table unread nothing could be offered or picked, so "no
      // profile selected" is not a choice of the default K: the slot keeps the
      // index it is on. Only for the filament it already holds — an index is a
      // profile of one filament, and another family starts from the default.
      const keepLiveIdx =
        !kProfile
        && kprofilesUnreadRef.current
        && slotInfo.caliIdx != null
        && slotInfo.caliIdx >= 0
        && selectedPresetId === slotInfo.trayInfoIdx;
      const caliIdx = kProfile?.slot_id ?? (keepLiveIdx ? slotInfo.caliIdx! : -1);
      const color = colorHex || slotInfo.trayColor?.slice(0, 6) || 'FFFFFF';
      const kValue = kProfile?.k_value ? parseFloat(kProfile.k_value) : 0;

      const result = await api.configureAmsSlot(printerId, slotInfo.amsId, slotInfo.trayId, {
        tray_info_idx: selectedPresetId,
        tray_type: fam?.filament_type || '',
        tray_sub_brands: fam?.alias || '',
        tray_color: color + 'FF', // Add alpha
        // 0 = "let the backend builder take them from the catalog preset
        // for this printer" (0 falls through to the catalog inside
        // build_slot_assignment's temp_overrides handling).
        nozzle_temp_min: 0,
        nozzle_temp_max: 0,
        cali_idx: caliIdx,
        nozzle_diameter: nozzleDiameter,
        setting_id: '',
        kprofile_filament_id: kProfile?.filament_id,
        kprofile_setting_id: kProfile?.setting_id || undefined,
        k_value: kValue,
      });
      return result;
    },
    onSuccess: (result) => {
      const warnings = result?.warnings ?? [];
      setConfigureWarnings(warnings);
      setShowSuccess(true);
      onSuccess?.();
      // Close after showing success briefly — longer when there is something
      // to read: "Configured" with a K that never left must not flash by.
      setTimeout(() => {
        setShowSuccess(false);
        onClose();
      }, warnings.length > 0 ? 6000 : 1500);
    },
  });

  // Reset slot mutation — destructive, so it runs only from the confirm.
  const [confirmReset, setConfirmReset] = useState(false);
  const resetMutation = useMutation({
    mutationFn: async () => {
      return api.resetAmsSlot(printerId, slotInfo.amsId, slotInfo.trayId);
    },
    onSuccess: () => {
      setShowSuccess(true);
      onSuccess?.();
      setTimeout(() => {
        setShowSuccess(false);
        onClose();
      }, 1500);
    },
  });

  // Unified item shape kept for the existing list JSX; ids are FAMILY ids.
  type PresetItem = { id: string; name: string; source: 'orca_cloud' | 'cloud' | 'local' | 'builtin'; isUser: boolean };

  const filteredPresets = useMemo(() => {
    const query = searchQuery.toLowerCase();
    const items: PresetItem[] = [];
    for (const fam of familiesData || []) {
      const hay = `${fam.alias} ${fam.vendor || ''} ${fam.filament_type || ''} ${fam.filament_id}`.toLowerCase();
      if (query && !hay.includes(query)) continue;
      const source: PresetItem['source'] =
        fam.origin === 'system'
          ? 'builtin'
          : fam.origin === 'cloud_orca'
            ? 'orca_cloud'
            : fam.origin === 'local' || fam.origin === 'authored'
              ? 'local'
              : 'cloud';
      const label = [fam.alias, fam.vendor && fam.vendor !== 'Generic' ? null : null].filter(Boolean).join('');
      items.push({ id: fam.filament_id, name: label || fam.alias, source, isUser: fam.origin !== 'system' });
    }
    // Custom families first (that's what the user came to pick), then official.
    return items.sort((a, b) => {
      if (a.isUser !== b.isUser) return a.isUser ? -1 : 1;
      return a.name.localeCompare(b.name);
    });
  }, [familiesData, searchQuery]);

  // Selected family info for colour matching + the K-profile name fallback.
  const selectedPresetInfo = useMemo(() => {
    if (!selectedPresetId) return null;
    const fam = (familiesData || []).find(f => f.filament_id === selectedPresetId);
    if (!fam) return { fullName: selectedPresetId, material: '', brand: '', variant: '' };
    return {
      fullName: fam.alias,
      material: fam.filament_type || '',
      brand: fam.vendor && fam.vendor !== 'Generic' ? fam.vendor : '',
      variant: '',
    };
  }, [selectedPresetId, familiesData]);

  // For backwards compatibility with the label
  const selectedMaterial = selectedPresetInfo?.fullName || '';

  // Own spools stay distinct from the manufacturer's exact-series palette.
  const inventoryColors = useMemo(() => {
    return (familyColors ?? []).map(color => ({
      id: color.hex_color.slice(1),
      hex_color: color.hex_color,
      color_name: color.color_name,
    }));
  }, [familyColors]);

  // The selected id IS the family id — the same identity the printer's
  // K-profile table uses. No conversion, no cloud detail round-trip.
  const targetFilamentId = selectedPresetId || null;

  // A direct rack (H3C / P3C): Studio lists every PrintTool's row of the slot's spec, sorted by
  // `nozzle_pos` and prefixed "N | name" (AMSMaterialsSetting.cpp); names repeat across
  // PrintTools, so an option is the row's cali_idx there, its name elsewhere.
  const isRack = (kprofilesData?.print_tool_count ?? 0) > 0;
  const kOptionValue = (profile: KProfile) => (isRack ? String(profile.slot_id) : profile.name);

  const matchingKProfiles = useMemo(() => {
    if (!kprofilesData?.profiles) return [];
    const rack = (kprofilesData.print_tool_count ?? 0) > 0;

    // Match through the shared helper rather than a bare `filament_id ===`
    // (#1688/#1689). It keeps our id-is-authoritative precedence — the id
    // comes from `resolveTargetFilamentId`, which collapses a custom preset
    // onto its inherited base, so an id mismatch is a real mismatch — but it
    // also gives us the name fallback for presets that resolve NO id at all.
    // That last part matters: an Orca Cloud preset's id is a UUID that
    // normalises to null, and the old id-only filter short-circuited to an
    // empty list, so the K-profile dropdown was permanently blank there.
    const filtered = selectedPresetInfo
      ? kprofilesData.profiles.filter(p =>
          isMatchingCalibration(
            { name: p.name, filament_id: p.filament_id },
            {
              material: selectedPresetInfo.material,
              brand: selectedPresetInfo.brand,
              subtype: selectedPresetInfo.variant,
            },
            targetFilamentId,
          )
          // Only the flow type fitted to this slot's nozzle, as BambuStudio
          // offers them (AMSMaterialsSetting.cpp) — a K measured through a
          // High Flow nozzle says nothing about a Standard one. A profile whose
          // table declares no nozzle (X1C) and a printer that reports no flow
          // both stay unfiltered: silence is not "Standard".
          && (!nozzleFlow || !p.nozzle_id || nozzleFlowFromId(p.nozzle_id) === nozzleFlow),
        )
      : [];

    // Deduplicate profiles with same name and k_value (multi-nozzle printers
    // have duplicates). Prefer the profile matching the slot's extruder
    // (ext-R uses extruder 0, ext-L uses extruder 1). A rack keeps each
    // PrintTool's row, as Studio lists them.
    const seen = new Map<string, KProfile>();
    for (const profile of filtered) {
      const key = rack
        ? `${profile.name}|${profile.k_value}|${profile.nozzle_pos ?? -1}`
        : `${profile.name}|${profile.k_value}`;
      const existing = seen.get(key);
      if (!existing) {
        seen.set(key, profile);
      } else if (slotInfo.extruderId !== undefined && profile.extruder_id === slotInfo.extruderId && existing.extruder_id !== slotInfo.extruderId) {
        seen.set(key, profile);
      }
    }

    const result = Array.from(seen.values());
    if (rack) result.sort((a, b) => (a.nozzle_pos ?? -1) - (b.nozzle_pos ?? -1));

    // Safety net (#1689): always surface the slot's CURRENTLY-BOUND K-profile
    // (by cali_idx / slot_id) even when it matched neither by id nor by name.
    // A spool assigned under "Generic PLA" can have a custom profile actively
    // bound on the printer whose filament_id differs from the preset. Without
    // this the dropdown is empty, and because Save only requires a preset,
    // `caliIdx` falls to -1 and the configure mutation sends
    // `extrusion_cali_sel: -1` — silently CLEARING the printer's binding while
    // the printer card's hover-card still shows the profile. Gated on
    // activeIdx > 0 so caliIdx 0/null can't leak an unrelated profile in.
    //
    // Only while the dialog still names the filament the slot HOLDS (upstream
    // 02e39b18b): the bound profile is a calibration of that filament, and
    // offering — and pre-selecting — it after the operator picked another one
    // saved a PETG slot bound to a PLA calibration. BambuStudio offers a slot
    // its own filament's profiles only and sends -1 otherwise
    // (AMSMaterialsSetting.cpp). A slot that reports no filament id has
    // nothing to compare with and keeps the net.
    const familyChanged = !!slotInfo.trayInfoIdx && !!selectedPresetId && selectedPresetId !== slotInfo.trayInfoIdx;
    const activeIdx = slotInfo.caliIdx;
    if (!familyChanged && activeIdx != null && activeIdx > 0 && !result.some(p => p.slot_id === activeIdx)) {
      const active = kprofilesData.profiles.find(
        p => p.slot_id === activeIdx && (slotInfo.extruderId === undefined || p.extruder_id === slotInfo.extruderId),
      );
      if (active) result.unshift(active);
    }

    return result;
  }, [kprofilesData?.profiles, kprofilesData?.print_tool_count, selectedPresetInfo, targetFilamentId, nozzleFlow, slotInfo.extruderId, slotInfo.caliIdx, slotInfo.trayInfoIdx, selectedPresetId]);

  // Pre-select current profile when modal opens, reset when closes
  useEffect(() => {
    if (isOpen) {
      // The tray already reports the family id — that IS the selection.
      if (slotInfo.trayInfoIdx) {
        setSelectedPresetId(slotInfo.trayInfoIdx);
      }

      // Pre-populate color from current slot (black is valid - empty slots don't pass trayColor)
      if (slotInfo.trayColor) {
        const hex = slotInfo.trayColor.slice(0, 6);
        if (hex) {
          setColorHex(hex);
        }
      }
    } else {
      // Reset when modal closes
      setSelectedPresetId('');
      setSelectedKProfile(null);
      setColorHex('');
      setColorInput('');
      setSearchQuery('');
      setShowSuccess(false);
      setConfigureWarnings([]);
      scrolledToRef.current = '';
    }
  }, [isOpen, slotInfo.trayInfoIdx, slotInfo.trayColor]);

  // Auto-select best matching K profile when preset changes
  useEffect(() => {
    if (matchingKProfiles.length > 0) {
      // Prefer the currently-active K-profile (by cali_idx) if available
      if (slotInfo.caliIdx != null && slotInfo.caliIdx > 0) {
        const active = matchingKProfiles.find(p => p.slot_id === slotInfo.caliIdx);
        if (active) {
          setSelectedKProfile(active);
          return;
        }
      }
      // Fallback: first matching profile
      setSelectedKProfile(matchingKProfiles[0]);
    } else {
      setSelectedKProfile(null);
    }
  }, [selectedPresetId, matchingKProfiles, slotInfo.caliIdx]);

  const isLoading = familiesLoading || kprofilesLoading;

  // Scroll selected preset into view when data finishes loading or the selection changes.
  // Uses a ref guard so scrollIntoView only fires once per selection, preventing the
  // infinite scroll loop that occurred on Windows with inline callback refs.
  useEffect(() => {
    if (!isLoading && selectedPresetId && selectedPresetId !== scrolledToRef.current) {
      const raf = requestAnimationFrame(() => {
        const el = document.querySelector(`[data-preset-id="${CSS.escape(selectedPresetId)}"]`);
        if (el) {
          scrolledToRef.current = selectedPresetId;
          el.scrollIntoView({ block: 'nearest' });
        }
      });
      return () => cancelAnimationFrame(raf);
    }
  }, [selectedPresetId, isLoading]);

  const familyColorChoices = (
    <>
      {catalogColorsFailed && (
        <p role="status" className="text-xs text-bambu-gray mb-2">{t('configureAmsSlot.catalogColorsUnavailable')}</p>
      )}
      {[
        { label: t('configureAmsSlot.catalogColors'), colors: catalogColors },
        { label: t('configureAmsSlot.inventoryColors'), colors: inventoryColors },
      ].filter(group => group.colors.length > 0).map(group => (
        <div key={group.label} role="group" aria-label={group.label} className="mb-3">
          <p className="text-xs text-bambu-gray mb-1.5">{group.label}</p>
          <div className="flex flex-wrap gap-1.5">
            {group.colors.map(entry => (
              <button
                key={entry.id}
                onClick={() => {
                  setColorHex(entry.hex_color.replace('#', '').toUpperCase());
                  setColorInput(entry.color_name);
                }}
                className={`h-7 px-2 rounded-md border-2 transition-all flex items-center gap-1.5 ${
                  colorHex === entry.hex_color.replace('#', '').toUpperCase()
                    ? 'border-bambu-green scale-105'
                    : 'border-white/20 hover:border-white/40'
                }`}
                data-hint={entry.color_name}
              >
                <span className="w-4 h-4 rounded-full border border-black/20 flex-shrink-0"
                  style={{ backgroundColor: entry.hex_color }} />
                <span className="text-xs text-white whitespace-nowrap">{entry.color_name}</span>
              </button>
            ))}
          </div>
        </div>
      ))}
    </>
  );

  if (!isOpen) return null;
  const canSave = selectedPresetId && !configureMutation.isPending;

  // Get display color (custom or slot default)
  // Not cut to six: a clear tray reports RRGGBB00, and cutting the alpha off
  // previewed it as solid black (#2912). `colorHex` is the edited form value and
  // always six characters, so only the tray fallback ever carries an alpha.
  const displayColor = colorHex || slotInfo.trayColor || 'FFFFFF';

  return (
    <Modal
      onClose={onClose}
      labelledBy={headingId}
      size={fullScreen ? 'full' : 'lg'}
      bodyClassName="flex flex-col"
      header={
        <>
          <Settings2 className="w-5 h-5 text-bambu-blue" />
          <h2 id={headingId} className="text-lg font-semibold text-white">{t('configureAmsSlot.title')}</h2>
          {/* Inline slot info in fullScreen mode */}
          {fullScreen && (
            <div className="flex items-center gap-2 ml-4 text-sm text-bambu-gray">
              <span className="text-white/30">|</span>
              {slotInfo.trayColor && (
                <span
                  className="w-4 h-4 rounded-full border border-black/20"
                  style={getSwatchStyle(slotInfo.trayColor)}
                />
              )}
              <span className="text-white/70">
                {t('configureAmsSlot.slotLabel', { ams: getAmsLabel(slotInfo.amsId, slotInfo.trayCount), slot: slotInfo.trayId + 1 })}
              </span>
              {slotInfo.traySubBrands && (
                <span>({slotInfo.traySubBrands})</span>
              )}
            </div>
          )}
        </>
      }
    >
      {/* Content */}
      <div className={`p-4 overflow-y-auto ${fullScreen ? 'flex-1 min-h-0' : 'space-y-4 max-h-[60vh]'}`}>
        {/* Success overlay */}
        {showSuccess && (
          <div className="absolute inset-0 bg-bambu-dark-secondary/95 z-10 flex items-center justify-center rounded-xl">
            <div className="text-center space-y-3">
              <CheckCircle2 className="w-16 h-16 text-bambu-green mx-auto" />
              <p className="text-lg font-semibold text-white">{t('configureAmsSlot.slotConfigured')}</p>
              <p className="text-sm text-bambu-gray">{t('configureAmsSlot.settingsSentToPrinter')}</p>
              {configureWarnings.map(code => (
                <p key={code} role="alert" className="text-sm text-amber-700 dark:text-amber-400 max-w-sm mx-auto">
                  {t(`configureAmsSlot.warnings.${code}`, { defaultValue: code })}
                </p>
              ))}
            </div>
          </div>
        )}

        {/* Slot info */}
        {!fullScreen && (
          <div className="p-3 bg-bambu-dark rounded-lg border border-bambu-dark-tertiary">
            <p className="text-xs text-bambu-gray mb-1">{t('configureAmsSlot.configuringSlot')}</p>
            <div className="flex items-center gap-2">
              {slotInfo.trayColor && (
                <span
                  className="w-4 h-4 rounded-full border border-black/20"
                  style={getSwatchStyle(slotInfo.trayColor)}
                />
              )}
              <span className="text-white font-medium">
                {t('configureAmsSlot.slotLabel', { ams: getAmsLabel(slotInfo.amsId, slotInfo.trayCount), slot: slotInfo.trayId + 1 })}
              </span>
              {slotInfo.traySubBrands && (
                <span className="text-bambu-gray">({slotInfo.traySubBrands})</span>
              )}
            </div>
          </div>
        )}

        <div className={fullScreen ? 'mb-4' : undefined}>
          <ConfigureSlotNotice
            printerId={printerId}
            amsId={slotInfo.amsId}
            trayId={slotInfo.trayId}
            pickedHex={colorHex || slotInfo.trayColor?.slice(0, 6) || ''}
            onUseSpoolColor={hex => {
              setColorHex(hex);
              setColorInput(hex);
            }}
          />
        </div>

        {isLoading ? (
          <div className="flex justify-center py-8">
            <Loader2 className="w-6 h-6 text-bambu-green animate-spin" />
          </div>
        ) : fullScreen ? (
          /* Two-column layout for kiosk display */
          <div className="flex gap-4 h-full">
            {/* Left column: Filament preset list (takes full height) */}
            <div className="w-1/2 flex flex-col min-h-0">
              <label className="block text-sm text-bambu-gray mb-2">
                {t('configureAmsSlot.filamentProfile')} <span className="text-red-600 dark:text-red-400">*</span>
              </label>
              <input
                type="text"
                placeholder={t('configureAmsSlot.searchPresets')}
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white placeholder:text-bambu-gray focus:border-bambu-green focus:outline-none mb-2 shrink-0"
              />
              <div className="flex-1 min-h-0 overflow-y-auto space-y-1">
                {filteredPresets.length === 0 ? (
                  <p className="text-center py-4 text-bambu-gray">
                    {((familiesData?.length ?? 0) === 0)
                      ? t('configureAmsSlot.noPresetsAvailable')
                      : t('configureAmsSlot.noMatchingPresets')}
                  </p>
                ) : (
                  filteredPresets.map((preset) => (
                    <button
                      key={preset.id}
                      data-preset-id={preset.id}
                      onClick={() => setSelectedPresetId(preset.id)}
                      className={`group w-full p-2 rounded-lg border text-left transition-colors ${
                        selectedPresetId === preset.id
                          ? 'bg-bambu-green/20 border-bambu-green'
                          : 'bg-bambu-dark border-bambu-dark-tertiary hover:border-bambu-gray'
                      }`}
                    >
                      <div className="flex items-center justify-between">
                        <span className="text-white text-sm truncate group-hover:whitespace-normal group-hover:break-all" data-hint={preset.name}>{preset.name}</span>
                        <div className="flex items-center gap-1 flex-shrink-0">
                          {preset.source === 'local' && (
                            <span className="text-xs px-1.5 py-0.5 rounded bg-green-100 dark:bg-green-500/20 text-green-700 dark:text-green-400">
                              {t('profiles.localProfiles.badge')}
                            </span>
                          )}
                          {preset.source === 'orca_cloud' && (
                            <span className="text-xs px-1.5 py-0.5 rounded bg-purple-100 dark:bg-purple-500/20 text-purple-700 dark:text-purple-400">
                              {t('configureAmsSlot.orcaCloud')}
                            </span>
                          )}
                          {preset.source === 'cloud' && (
                            <span className="text-xs px-1.5 py-0.5 rounded bg-bambu-blue/20 text-bambu-blue">
                              {t('configureAmsSlot.bambuCloud')}
                            </span>
                          )}
                          {preset.source === 'builtin' && (
                            <span className="text-xs px-1.5 py-0.5 rounded bg-amber-100 dark:bg-amber-500/20 text-amber-700 dark:text-amber-400">
                              {t('configureAmsSlot.builtin')}
                            </span>
                          )}
                          {preset.isUser && (
                            <span className="text-xs px-1.5 py-0.5 rounded bg-bambu-blue/20 text-bambu-blue">
                              {t('configureAmsSlot.custom')}
                            </span>
                          )}
                        </div>
                      </div>
                    </button>
                  ))
                )}
              </div>
            </div>

            {/* Right column: K Profile + Color */}
            <div className="w-1/2 flex flex-col gap-4 min-h-0 overflow-y-auto">
              {/* K Profile Select */}
              <div>
                <label className="block text-sm text-bambu-gray mb-2">
                  {t('configureAmsSlot.kProfileLabel')}
                  {selectedMaterial && (
                    <span className="ml-2 text-xs text-bambu-blue">
                      {t('configureAmsSlot.filteringFor', { material: selectedMaterial })}
                    </span>
                  )}
                </label>
                {matchingKProfiles.length > 0 ? (
                  <Select
                    className="w-full"
                    value={selectedKProfile ? kOptionValue(selectedKProfile) : ''}
                    onChange={(e) => {
                      const profile = matchingKProfiles.find(p => kOptionValue(p) === e.target.value);
                      setSelectedKProfile(profile || null);
                    }}
                  >
                    <option value="">{t('configureAmsSlot.noKProfile')}</option>
                    {matchingKProfiles.map((profile) => (
                      <option key={`${profile.name}-${profile.extruder_id}-${profile.slot_id}`} value={kOptionValue(profile)}>
                        {isRack ? `${slotKOptionPrefix(profile)} | ` : ''}{profile.name} (K={profile.k_value})
                      </option>
                    ))}
                  </Select>
                ) : selectedPresetId ? (
                  <p className="text-sm text-bambu-gray italic py-2">
                    {t('configureAmsSlot.noMatchingKProfiles')}
                  </p>
                ) : (
                  <span className="inline-block text-xs px-2 py-1 rounded bg-amber-100 dark:bg-amber-500/20 text-amber-700 dark:text-amber-400 border border-amber-300 dark:border-amber-500/30">
                    {t('configureAmsSlot.selectFilamentFirst')}
                  </span>
                )}
                {selectedKProfile && (
                  <p className="text-xs text-bambu-green mt-1">
                    {t('configureAmsSlot.kFromCalibration', { value: selectedKProfile.k_value })}
                  </p>
                )}
              </div>

              {/* Custom color */}
              <div>
                <label className="block text-sm text-bambu-gray mb-2">
                  {t('configureAmsSlot.customColorLabel')}
                </label>
                {familyColorChoices}
                <div className="flex flex-wrap gap-1.5 mb-2">
                  {QUICK_COLORS_BASIC.map((color) => (
                    <button
                      key={color.hex}
                      onClick={() => {
                        setColorHex(color.hex);
                        setColorInput(color.name);
                      }}
                      className={`w-7 h-7 rounded-md border-2 transition-all ${
                        colorHex === color.hex
                          ? 'border-bambu-green scale-110'
                          : 'border-white/20 hover:border-white/40'
                      }`}
                      style={{ backgroundColor: `#${color.hex}` }}
                      aria-label={color.name} data-hint={color.name}
                    />
                  ))}
                  <button
                    onClick={() => setShowExtendedColors(!showExtendedColors)}
                    className="w-7 h-7 rounded-md border-2 border-white/20 hover:border-white/40 flex items-center justify-center text-white/60 hover:text-white/80 transition-all text-xs"
                    aria-label={showExtendedColors ? t('configureAmsSlot.showLessColors') : t('configureAmsSlot.showMoreColors')} data-hint={showExtendedColors ? t('configureAmsSlot.showLessColors') : t('configureAmsSlot.showMoreColors')}
                  >
                    {showExtendedColors ? '−' : '+'}
                  </button>
                </div>
                {showExtendedColors && (
                  <div className="flex flex-wrap gap-1.5 mb-2">
                    {QUICK_COLORS_EXTENDED.map((color) => (
                      <button
                        key={color.hex}
                        onClick={() => {
                          setColorHex(color.hex);
                          setColorInput(color.name);
                        }}
                        className={`w-7 h-7 rounded-md border-2 transition-all ${
                          colorHex === color.hex
                            ? 'border-bambu-green scale-110'
                            : 'border-white/20 hover:border-white/40'
                        }`}
                        style={{ backgroundColor: `#${color.hex}` }}
                        aria-label={color.name} data-hint={color.name}
                      />
                    ))}
                  </div>
                )}
                <div className="flex gap-2 items-center">
                  <div
                    className="w-10 h-10 rounded-lg border-2 border-white/20 flex-shrink-0"
                    style={getSwatchStyle(displayColor)}
                  />
                  <input
                    type="text"
                    placeholder={t('configureAmsSlot.colorPlaceholder')}
                    value={colorInput}
                    onChange={(e) => {
                      const input = e.target.value;
                      setColorInput(input);
                      const nameHex = colorNameToHex(input);
                      if (nameHex) {
                        setColorHex(nameHex);
                      } else {
                        const cleaned = input.replace(/[^0-9A-Fa-f]/g, '').toUpperCase();
                        if (cleaned.length === 6) {
                          setColorHex(cleaned);
                        } else if (cleaned.length === 3) {
                          setColorHex(cleaned.split('').map(c => c + c).join(''));
                        }
                      }
                    }}
                    className="flex-1 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white placeholder:text-bambu-gray focus:border-bambu-green focus:outline-none text-sm"
                  />
                  {colorHex && (
                    <button
                      onClick={() => {
                        setColorHex('');
                        setColorInput('');
                      }}
                      className="px-2 py-1 text-xs text-bambu-gray hover:text-white bg-bambu-dark-tertiary rounded"
                      data-hint={t('configureAmsSlot.clearCustomColor')}
                    >
                      {t('configureAmsSlot.clear')}
                    </button>
                  )}
                </div>
                {colorHex && (
                  <p className="text-xs text-bambu-gray mt-1.5">
                    {t('configureAmsSlot.hexLabel', { hex: colorHex })}
                  </p>
                )}
              </div>
            </div>
          </div>
        ) : (
          <>
            {/* Filament Profile Select */}
            <div>
              <label className="block text-sm text-bambu-gray mb-2">
                {t('configureAmsSlot.filamentProfile')} <span className="text-red-600 dark:text-red-400">*</span>
              </label>
              <div className="relative">
                <input
                  type="text"
                  placeholder={t('configureAmsSlot.searchPresets')}
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white placeholder:text-bambu-gray focus:border-bambu-green focus:outline-none mb-2"
                />
                <div className="max-h-48 overflow-y-auto space-y-1">
                  {filteredPresets.length === 0 ? (
                    <p className="text-center py-4 text-bambu-gray">
                      {((familiesData?.length ?? 0) === 0)
                        ? t('configureAmsSlot.noPresetsAvailable')
                        : t('configureAmsSlot.noMatchingPresets')}
                    </p>
                  ) : (
                    filteredPresets.map((preset) => (
                      <button
                        key={preset.id}
                        data-preset-id={preset.id}
                        onClick={() => setSelectedPresetId(preset.id)}
                        className={`group w-full p-2 rounded-lg border text-left transition-colors ${
                          selectedPresetId === preset.id
                            ? 'bg-bambu-green/20 border-bambu-green'
                            : 'bg-bambu-dark border-bambu-dark-tertiary hover:border-bambu-gray'
                        }`}
                      >
                        <div className="flex items-center justify-between">
                          <span className="text-white text-sm truncate group-hover:whitespace-normal group-hover:break-all" data-hint={preset.name}>{preset.name}</span>
                          <div className="flex items-center gap-1 flex-shrink-0">
                            {preset.source === 'local' && (
                              <span className="text-xs px-1.5 py-0.5 rounded bg-green-100 dark:bg-green-500/20 text-green-700 dark:text-green-400">
                                {t('profiles.localProfiles.badge')}
                              </span>
                            )}
                            {preset.source === 'orca_cloud' && (
                              <span className="text-xs px-1.5 py-0.5 rounded bg-purple-100 dark:bg-purple-500/20 text-purple-700 dark:text-purple-400">
                                {t('configureAmsSlot.orcaCloud')}
                              </span>
                            )}
                            {preset.source === 'cloud' && (
                              <span className="text-xs px-1.5 py-0.5 rounded bg-bambu-blue/20 text-bambu-blue">
                                {t('configureAmsSlot.bambuCloud')}
                              </span>
                            )}
                            {preset.source === 'builtin' && (
                              <span className="text-xs px-1.5 py-0.5 rounded bg-amber-100 dark:bg-amber-500/20 text-amber-700 dark:text-amber-400">
                                {t('configureAmsSlot.builtin')}
                              </span>
                            )}
                            {preset.isUser && (
                              <span className="text-xs px-1.5 py-0.5 rounded bg-bambu-blue/20 text-bambu-blue">
                                {t('configureAmsSlot.custom')}
                              </span>
                            )}
                          </div>
                        </div>
                      </button>
                    ))
                  )}
                </div>
              </div>
            </div>

            {/* K Profile Select */}
            <div>
              <label className="block text-sm text-bambu-gray mb-2">
                {t('configureAmsSlot.kProfileLabel')}
                {selectedMaterial && (
                  <span className="ml-2 text-xs text-bambu-blue">
                    {t('configureAmsSlot.filteringFor', { material: selectedMaterial })}
                  </span>
                )}
              </label>
              {kprofilesUnread ? (
                <p role="status" className="text-sm text-amber-700 dark:text-amber-400 py-2">
                  {t('configureAmsSlot.kProfilesUnread')}
                </p>
              ) : matchingKProfiles.length > 0 ? (
                <Select
                  className="w-full"
                  value={selectedKProfile ? kOptionValue(selectedKProfile) : ''}
                  onChange={(e) => {
                    const profile = matchingKProfiles.find(p => kOptionValue(p) === e.target.value);
                    setSelectedKProfile(profile || null);
                  }}
                >
                  <option value="">{t('configureAmsSlot.noKProfile')}</option>
                  {matchingKProfiles.map((profile) => (
                    <option key={`${profile.name}-${profile.extruder_id}-${profile.slot_id}`} value={kOptionValue(profile)}>
                      {isRack ? `${slotKOptionPrefix(profile)} | ` : ''}{profile.name} (K={profile.k_value})
                    </option>
                  ))}
                </Select>
              ) : selectedPresetId ? (
                <p className="text-sm text-bambu-gray italic py-2">
                  {t('configureAmsSlot.noMatchingKProfiles')}
                </p>
              ) : (
                <span className="inline-block text-xs px-2 py-1 rounded bg-amber-100 dark:bg-amber-500/20 text-amber-700 dark:text-amber-400 border border-amber-300 dark:border-amber-500/30">
                  {t('configureAmsSlot.selectFilamentFirst')}
                </span>
              )}
              {selectedKProfile && (
                <p className="text-xs text-bambu-green mt-1">
                  {t('configureAmsSlot.kFromCalibration', { value: selectedKProfile.k_value })}
                </p>
              )}
            </div>

            {/* Optional: Custom color */}
            <div>
              <label className="block text-sm text-bambu-gray mb-2">
                {t('configureAmsSlot.customColorLabel')}
              </label>
              {/* Catalog colors matching selected preset */}
              {familyColorChoices}
              {/* Quick color buttons */}
              <div className="flex flex-wrap gap-1.5 mb-2">
                {QUICK_COLORS_BASIC.map((color) => (
                  <button
                    key={color.hex}
                    onClick={() => {
                      setColorHex(color.hex);
                      setColorInput(color.name);
                    }}
                    className={`w-7 h-7 rounded-md border-2 transition-all ${
                      colorHex === color.hex
                        ? 'border-bambu-green scale-110'
                        : 'border-white/20 hover:border-white/40'
                    }`}
                    style={{ backgroundColor: `#${color.hex}` }}
                    aria-label={color.name} data-hint={color.name}
                  />
                ))}
                <button
                  onClick={() => setShowExtendedColors(!showExtendedColors)}
                  className="w-7 h-7 rounded-md border-2 border-white/20 hover:border-white/40 flex items-center justify-center text-white/60 hover:text-white/80 transition-all text-xs"
                  aria-label={showExtendedColors ? t('configureAmsSlot.showLessColors') : t('configureAmsSlot.showMoreColors')} data-hint={showExtendedColors ? t('configureAmsSlot.showLessColors') : t('configureAmsSlot.showMoreColors')}
                >
                  {showExtendedColors ? '−' : '+'}
                </button>
              </div>
              {/* Extended colors (collapsible) */}
              {showExtendedColors && (
                <div className="flex flex-wrap gap-1.5 mb-2">
                  {QUICK_COLORS_EXTENDED.map((color) => (
                    <button
                      key={color.hex}
                      onClick={() => {
                        setColorHex(color.hex);
                        setColorInput(color.name);
                      }}
                      className={`w-7 h-7 rounded-md border-2 transition-all ${
                        colorHex === color.hex
                          ? 'border-bambu-green scale-110'
                          : 'border-white/20 hover:border-white/40'
                      }`}
                      style={{ backgroundColor: `#${color.hex}` }}
                      aria-label={color.name} data-hint={color.name}
                    />
                  ))}
                </div>
              )}
              {/* Color input: name or hex */}
              <div className="flex gap-2 items-center">
                <div
                  className="w-10 h-10 rounded-lg border-2 border-white/20 flex-shrink-0"
                  style={getSwatchStyle(displayColor)}
                />
                <input
                  type="text"
                  placeholder={t('configureAmsSlot.colorPlaceholder')}
                  value={colorInput}
                  onChange={(e) => {
                    const input = e.target.value;
                    setColorInput(input);

                    // Try to parse as color name first
                    const nameHex = colorNameToHex(input);
                    if (nameHex) {
                      setColorHex(nameHex);
                    } else {
                      // Try to parse as hex code
                      const cleaned = input.replace(/[^0-9A-Fa-f]/g, '').toUpperCase();
                      if (cleaned.length === 6) {
                        setColorHex(cleaned);
                      } else if (cleaned.length === 3) {
                        // Expand shorthand hex (e.g., F00 -> FF0000)
                        setColorHex(cleaned.split('').map(c => c + c).join(''));
                      }
                    }
                  }}
                  className="flex-1 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white placeholder:text-bambu-gray focus:border-bambu-green focus:outline-none text-sm"
                />
                {colorHex && (
                  <button
                    onClick={() => {
                      setColorHex('');
                      setColorInput('');
                    }}
                    className="px-2 py-1 text-xs text-bambu-gray hover:text-white bg-bambu-dark-tertiary rounded"
                    data-hint={t('configureAmsSlot.clearCustomColor')}
                  >
                    {t('configureAmsSlot.clear')}
                  </button>
                )}
              </div>
              {colorHex && (
                <p className="text-xs text-bambu-gray mt-1.5">
                  {t('configureAmsSlot.hexLabel', { hex: colorHex })}
                </p>
              )}
            </div>
          </>
        )}
      </div>

      {/* Footer */}
      <div className="flex flex-wrap justify-between gap-2 p-4 border-t border-bambu-dark-tertiary shrink-0">
        {/* Reset button on the left */}
        <Button
          variant="secondary"
          onClick={() => setConfirmReset(true)}
          disabled={printerBusy || resetMutation.isPending || configureMutation.isPending}
          data-hint={printerBusy ? t('configureAmsSlot.resetBlockedPrinting') : undefined}
          className="text-red-600 dark:text-red-400 hover:text-red-700 dark:hover:text-red-300 hover:bg-red-50 dark:hover:bg-red-500/10"
        >
          {resetMutation.isPending ? (
            <>
              <Loader2 className="w-4 h-4 animate-spin" />
              {t('configureAmsSlot.resetting')}
            </>
          ) : (
            <>
              <RotateCcw className="w-4 h-4" />
              {t('configureAmsSlot.resetSlot')}
            </>
          )}
        </Button>
        {/* Cancel and Configure buttons on the right */}
        <div className="flex gap-2 ml-auto">
          <Button variant="secondary" onClick={onClose}>
            {t('configureAmsSlot.cancel')}
          </Button>
          <Button
            onClick={() => configureMutation.mutate()}
            disabled={!canSave}
          >
            {configureMutation.isPending ? (
              <>
                <Loader2 className="w-4 h-4 animate-spin" />
                {t('configureAmsSlot.configuring')}
              </>
            ) : (
              <>
                <Settings2 className="w-4 h-4" />
                {t('configureAmsSlot.configureSlot')}
              </>
            )}
          </Button>
        </div>
      </div>

      {/* Error */}
      {(configureMutation.isError || resetMutation.isError) && (
        <div className="mx-4 mb-4 p-2 bg-red-100 dark:bg-red-500/20 border border-red-300 dark:border-red-500/50 rounded text-sm text-red-700 dark:text-red-400">
          {(configureMutation.error as Error)?.message || (resetMutation.error as Error)?.message}
        </div>
      )}

      {confirmReset && (
        <ConfirmModal
          title={t('configureAmsSlot.resetConfirmTitle')}
          message={t('configureAmsSlot.resetConfirmMessage')}
          confirmText={t('configureAmsSlot.resetSlot')}
          variant="danger"
          onConfirm={() => {
            setConfirmReset(false);
            resetMutation.mutate();
          }}
          onCancel={() => setConfirmReset(false)}
        />
      )}
    </Modal>
  );
}
