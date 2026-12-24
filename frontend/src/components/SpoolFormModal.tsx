import { useState, useEffect, useId, useMemo, useRef } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Loader2, Save, Beaker, Palette, Zap, Tag, Unlink, Link2, History } from 'lucide-react';
import { type FilamentFamily, api, ApiError } from '../api/client';
import type { InventorySpool, SlicerSetting, SpoolCatalogEntry, LocalPreset, SpoolmanBulkCreateResult, SpoolKProfileInput, SpoolmanFilamentEntry, ThreeDfpFilament } from '../api/client';
import { Button } from './Button';
import { Modal } from './Modal';
import { AssignToSlotModal } from './AssignToSlotModal';
import { LinkTagModal, type LinkTagTarget } from './LinkTagModal';
import { hasRfidTag } from '../utils/rfidTagLink';
import { formatSpoolDisplayName } from '../utils/spoolName';
import { useToast } from '../contexts/ToastContext';
import { useAuth } from '../contexts/AuthContext';
import type { SpoolFormData, PrinterWithCalibrations, ColorPreset, SpoolFormMode, NozzleTemps } from './spool-form/types';
import { defaultFormData, emptyNozzleTemps, spoolDetailsRequired, validateForm, SPOOLMAN_LINKED_FIELDS } from './spool-form/types';
import { calibrationSelectionKey, extractBrandsFromPresets, fetchPrinterCalibrations, loadLastSpool, loadRecentColors, normalizeSlicerCodeToFilamentId, nozzleTempsPayload, parsePresetName, parseProfileSelectionKey, profileSelectionKey, readNozzleTemps, resolveTargetFilamentId, saveLastSpool, saveRecentColor } from './spool-form/utils';
import type { LastSpool } from './spool-form/utils';
import { MATERIALS } from './spool-form/constants';
import { FilamentSection } from './spool-form/FilamentSection';
import { FamilyPicker } from './FamilyPicker';
import { CreateFilamentFamilyModal } from './CreateFilamentFamilyModal';
import { ColorSection } from './spool-form/ColorSection';
import { AdditionalSection } from './spool-form/AdditionalSection';
import { SpoolmanFilamentPicker } from './spool-form/SpoolmanFilamentPicker';
import { ThreeDfpSection } from './spool-form/ThreeDfpSection';
import { PrintLabelAfterSaveRow } from './spool-form/PrintLabelAfterSave';
import { useLabelAfterSave } from './spool-form/useLabelAfterSave';
import { PAProfileSection } from './spool-form/PAProfileSection';
import { SpoolUsageHistory } from './SpoolUsageHistory';
import { parseUTCDate, toDateTimeLocalValue } from '../utils/date';
import {
  invalidateInventoryLocations,
  invalidateSpoolAndLocationQueries,
} from '../utils/inventoryQueries';

type TabId = 'filament' | 'pa-profile' | 'usage';

const CLEAR_TAG_PAYLOAD = { tag_uid: null, tray_uuid: null, tag_type: null, data_origin: null };

// Defined in spool-form/types so validateForm can key off it without a
// circular import; re-exported here for the callers that already import it.
export type { SpoolFormMode } from './spool-form/types';

interface SpoolFormModalProps {
  isOpen: boolean;
  onClose: () => void;
  spool?: InventorySpool | null;
  labelKey?: string;
  /** 'create' = empty form, 'edit' = mutate the given spool, 'copy' =
   *  pre-fill from the given spool but POST a new row (serial / RFID tag
   *  cleared, weight_used reset to 0). Defaults to 'edit' when a spool is
   *  passed for backwards-compat with any caller still on the old contract. */
  mode?: SpoolFormMode;
  printersWithCalibrations?: PrinterWithCalibrations[];
  currencySymbol: string;
  onSpoolsCreated?: (spools: InventorySpool[]) => void;
  /** When true, CRUD operations target the Spoolman inventory proxy endpoints. */
  spoolmanMode?: boolean;
  /** Query key to invalidate after mutations (differs for Spoolman vs local). */
  spoolsQueryKey?: string[];
}

export function SpoolFormModal({
  isOpen,
  onClose,
  spool,
  labelKey,
  mode,
  printersWithCalibrations = [],
  currencySymbol,
  onSpoolsCreated,
  spoolmanMode = false,
  spoolsQueryKey = ['inventory-spools'],
}: SpoolFormModalProps) {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const headingId = useId();
  const queryClient = useQueryClient();
  const { showToast } = useToast();

  const refreshSpoolQueries = () =>
    invalidateSpoolAndLocationQueries(queryClient, spoolsQueryKey);

  // Resolve the operating mode. The `mode` prop wins; absent that we fall
  // back to the pre-feature shape (spool present → edit, otherwise create).
  const resolvedMode: SpoolFormMode = mode ?? (spool ? 'edit' : 'create');
  const isEditing = resolvedMode === 'edit';
  const isCopying = resolvedMode === 'copy';
  const isCreating = !isEditing && !isCopying;
  // Usage history is a TAB, not a trailer under the filament form. It is a
  // list that grows without bound, and pinned to the bottom of an already
  // long form it stretched the dialog past its own scroll box. It exists
  // for an existing spool of either inventory: the built-in one's ledger, or
  // the rows BamDude records for every print charge it sends to Spoolman.
  const showUsageTab = isEditing && !!spool;

  // Form state
  const [formData, setFormData] = useState<SpoolFormData>(defaultFormData);
  const [errors, setErrors] = useState<Partial<Record<keyof SpoolFormData, string>>>({});
  const [activeTab, setActiveTab] = useState<TabId>('filament');
  const [weightTouched, setWeightTouched] = useState(false);
  // The operator's tick to release a hand-entered weight to the AMS sync again.
  const [unlockWeight, setUnlockWeight] = useState(false);
  const [showAssignToSlot, setShowAssignToSlot] = useState(false);
  // Giving this spool's tag to the spool it belongs to (upstream #3658).
  const [moveTarget, setMoveTarget] = useState<LinkTagTarget | null>(null);
  const [movedTag, setMovedTag] = useState(false);
  useEffect(() => {
    setMoveTarget(null);
    setMovedTag(false);
  }, [isOpen, spool?.id]);
  // The spool is named in the assignment dialogs the way every list names it.
  const { data: uiPreferences } = useQuery({
    queryKey: ['ui-preferences'],
    queryFn: () => api.getUiPreferences(),
    enabled: showAssignToSlot,
  });
  const [coreWeightTouched, setCoreWeightTouched] = useState(false);
  // «Print a label after saving» – a new spool of the built-in inventory (upstream #3612).
  const labelAfterSave = useLabelAfterSave(isOpen && !isEditing && !spoolmanMode);
  // The 3D Filament Profiles filament the spool is linked to (upstream #2981).
  // Loaded with its own request, saved after the spool.
  const [threedfpFilamentId, setThreedfpFilamentId] = useState<number | null>(null);
  const threedfpTouchedRef = useRef(false);
  // The save reads the link here, not from state: its onSuccess can still be the
  // closure of the render before a lookup answered.
  const threedfpFilamentIdRef = useRef<number | null>(null);
  const [locationIdTouched, setLocationIdTouched] = useState(false);
  // Sent only when changed, so saving an unrelated edit cannot put back a
  // drying date an AMS cycle stamped while the form was open.
  const [lastDriedTouched, setLastDriedTouched] = useState(false);
  const [quickAdd, setQuickAdd] = useState(false);
  const [quantity, setQuantity] = useState(1);
  // Quantity is offered in quick-add mode and when copying a spool (upstream
  // #3748). Only a Quantity the user can see counts: turning Quick Add back off
  // hides the field, and must not leave a hidden N behind "Add Spool".
  const showQuantity = quickAdd || isCopying;
  // Optional nozzle range (upstream #3769). Not part of SpoolFormData: where it
  // came from decides whether it is sent. See NozzleTemps.
  const [nozzleTemps, setNozzleTemps] = useState<NozzleTemps>(emptyNozzleTemps);
  const [nozzleTempsError, setNozzleTempsError] = useState<'nozzleTempIncomplete' | 'nozzleTempInvalid' | null>(null);
  // The filament the range was last looked up for, so the form's own load of a
  // spool's filament does not count as picking one. `rangeSeed` holds what an
  // open is waiting for the form to load: the filament it will show, and
  // whether that filament (a new spool's) still gets its range looked up.
  const presetRangeFor = useRef('');
  const rangeSeed = useRef<{ expected: string; lookup: boolean } | null>(null);

  // Add Spool starts from the last spool created in this browser (upstream
  // #3619). `lastApplied` drives the hint with its «Clear»; `pendingLast` holds
  // the remembered values that point at other records (the location, the
  // empty-spool entry): they are put on the form only once their list has
  // loaded and still holds the record, so a deleted one never reaches the
  // request. A remembered family goes on at once, as a picked one would; the
  // server refuses one it no longer knows.
  const [lastApplied, setLastApplied] = useState<string | null>(null);
  const [pendingLast, setPendingLast] = useState<LastSpool | null>(null);
  // The remembered family's name, sent with it as a picked one's is.
  const [lastPresetName, setLastPresetName] = useState('');
  const [locationsLoaded, setLocationsLoaded] = useState(false);
  const [catalogLoaded, setCatalogLoaded] = useState(false);
  // Spoolman: the tare on the form came from memory and nobody set one in this
  // form. It is sent like a chosen one, and picking a Spoolman filament
  // releases it (see handleFilamentSelect).
  const tareFromMemory = useRef(false);
  // What a create remembers once it succeeds, taken when it is submitted.
  const rememberOnCreate = useRef<LastSpool | null>(null);

  // Same rule the validator enforces, so the " *" markers can never advertise
  // a requirement that is not checked — or hide one that is (#1905).
  const detailsRequired = spoolDetailsRequired(quickAdd, spoolmanMode, resolvedMode);

  // Cloud presets
  const [cloudPresets, setCloudPresets] = useState<SlicerSetting[]>([]);
  // undefined means untouched. null means explicitly cleared.
  const [pickedFamily, setPickedFamily] = useState<FilamentFamily | null>();
  const [createFamilyOpen, setCreateFamilyOpen] = useState(false);

  // Spool catalog
  const [spoolCatalog, setSpoolCatalog] = useState<SpoolCatalogEntry[]>([]);
  // Structured storage-location catalog (upstream #1505).
  const [storageLocations, setStorageLocations] = useState<{ id: number; name: string }[]>([]);

  // Local presets (OrcaSlicer imports)
  const [localPresets, setLocalPresets] = useState<LocalPreset[]>([]);

  // Built-in filaments (cloud-free fallback / dedup floor)

  // Color catalog
  const [colorCatalog, setColorCatalog] = useState<{ manufacturer: string; color_name: string; hex_color: string; material: string | null }[]>([]);

  // Color state
  const [recentColors, setRecentColors] = useState<ColorPreset[]>([]);

  // PA Profile state
  const [fetchedCalibrations, setFetchedCalibrations] = useState<PrinterWithCalibrations[]>([]);
  const [loadingCalibrations, setLoadingCalibrations] = useState(false);
  const [selectedProfiles, setSelectedProfiles] = useState<Set<string>>(new Set());
  const [expandedPrinters, setExpandedPrinters] = useState<Set<string>>(new Set());

  // Use prop if provided, otherwise use self-fetched data
  const resolvedCalibrations = printersWithCalibrations.length > 0
    ? printersWithCalibrations
    : fetchedCalibrations;
  // Loading state forwarded to PAProfileSection — only relevant for the
  // self-fetched path (parent-provided calibrations are already resolved).
  const calibrationsLoading = printersWithCalibrations.length === 0 && loadingCalibrations;

  // Count selected PA profiles for the tab badge — only those bound to a
  // non-archived printer (the same active-printer set the list shows), so a
  // spool still carrying a K-profile from a since-archived printer doesn't
  // inflate the badge past the printers actually offered for assignment.
  const activePrinterIds = new Set(resolvedCalibrations.map((pc) => pc.printer.id));
  const selectedProfileCount = Array.from(selectedProfiles).filter((key) =>
    activePrinterIds.has(parseProfileSelectionKey(key).printerId),
  ).length;

  // Fetch Spoolman filament catalog when in Spoolman mode
  // retry:false — Spoolman may be intentionally disabled (400); don't flood the server
  const { data: spoolmanFilaments = [], isLoading: isLoadingFilaments, error: filamentsError } = useQuery<SpoolmanFilamentEntry[], Error>({
    queryKey: ['spoolman-inventory-filaments'],
    queryFn: () => api.getSpoolmanInventoryFilaments(),
    enabled: spoolmanMode && isOpen,
    staleTime: 60_000,
    retry: false,
  });

  // Load recent colors on mount
  useEffect(() => {
    setRecentColors(loadRecentColors());
  }, []);

  // Fetch cloud presets and catalog when modal opens. Fetches Bambu Cloud
  // and Orca Cloud in parallel; merges Orca filaments into ``cloudPresets``
  // since ``OrcaProfileMeta`` is structurally identical to ``SlicerSetting``
  // (same fields, same semantics). ``cloudAuthenticated`` flips on if either
  // cloud is connected — the UI only uses it to gate "no cloud" hints.
  useEffect(() => {
    // ``cancelled`` gates every state setter so a fetch that resolves AFTER
    // the modal closes / unmounts can't fire setState on a torn-down
    // component. Without this guard the parallel Promise.allSettled chain
    // can still hit ``setLoadingCloudPresets(false)`` in its ``finally``
    // after vitest has dismantled the JSDOM window — surfaced as an
    // "Unhandled Rejection: window is not defined" in CI runs.
    let cancelled = false;
    if (isOpen) {
      const fetchData = async () => {
        try {
          const [bambuResult, orcaResult] = await Promise.allSettled([
            (async () => {
              const status = await api.getCloudStatus();
              if (!status.is_authenticated) return { connected: false, presets: [] as SlicerSetting[] };
              const presets = await api.getFilamentPresets();
              return { connected: true, presets };
            })(),
            (async () => {
              const status = await api.orcaCloudStatus();
              if (!status.connected) return { connected: false, presets: [] as SlicerSetting[] };
              const list = await api.orcaCloudListProfiles();
              // OrcaProfileMeta is structurally identical to SlicerSetting.
              return { connected: true, presets: list.filament as unknown as SlicerSetting[] };
            })(),
          ]);
          if (cancelled) return;
          const bambuPresets = bambuResult.status === 'fulfilled' ? bambuResult.value.presets : [];
          const orcaPresets = orcaResult.status === 'fulfilled' ? orcaResult.value.presets : [];
          setCloudPresets([...bambuPresets, ...orcaPresets]);
        } catch (e) {
          if (cancelled) return;
          console.error('Failed to fetch cloud presets:', e);
        }
      };
      fetchData();
      setLocationsLoaded(false);
      setCatalogLoaded(false);
      if (!spoolmanMode) {
        api.getSpoolCatalog().then((c) => {
          if (cancelled) return;
          setSpoolCatalog(c);
          setCatalogLoaded(true);
        }).catch(console.error);
      }
      api.getColorCatalog().then(setColorCatalog).catch(console.error);
      api.getLocalPresets().then(r => setLocalPresets(r.filament)).catch(console.error);
      api.getLocations().then((locs) => {
        if (cancelled) return;
        setStorageLocations(locs.map((l) => ({ id: l.id, name: l.name })));
        setLocationsLoaded(true);
      }).catch(console.error);

      // Fetch printer calibrations if not provided via props
      if (printersWithCalibrations.length === 0) {
        (async () => {
          setLoadingCalibrations(true);
          try {
            const printers = await api.getPrinters();
            const statuses = await Promise.all(
              printers.map(p => api.getPrinterStatus(p.id).catch(() => null)),
            );
            const results: PrinterWithCalibrations[] = [];
            for (let i = 0; i < printers.length; i++) {
              const printer = printers[i];
              const status = statuses[i];
              const connected = status?.connected ?? false;
              let calibrations: PrinterWithCalibrations['calibrations'] = [];
              if (connected) {
                // Ask about every nozzle the printer reports, not just 0.4 —
                // otherwise a dual-nozzle machine's 0.6 mm profile for the same
                // filament is never fetched and the picker offers one of two (#2618).
                calibrations = await fetchPrinterCalibrations(printer.id, status);
              }
              results.push({ printer: { ...printer, connected }, calibrations });
            }
            setFetchedCalibrations(results);
          } catch (e) {
            console.error('Failed to fetch printer calibrations:', e);
          } finally {
            setLoadingCalibrations(false);
          }
        })();
      }
    }
    // The effect intentionally depends only on `isOpen` (and the prop-side
    // calibration count) — re-running on every spoolmanMode toggle would
    // race the in-flight async fetches with unmount/teardown and emit
    // "test environment was torn down" errors in vitest. spoolmanMode only
    // gates a single fetch (getSpoolCatalog) which is cheap enough to skip
    // when the modal opens in Spoolman mode.
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isOpen, printersWithCalibrations.length]);

  // Extract brands from presets
  const baseAvailableBrands = useMemo(() => {
    const presetBrands = extractBrandsFromPresets(cloudPresets, localPresets);
    const catalogBrands = colorCatalog
      .map(entry => entry.manufacturer?.trim())
      .filter((brand): brand is string => !!brand);
    const brandSet = new Set<string>([...presetBrands, ...catalogBrands]);
    return Array.from(brandSet).sort((a, b) => a.localeCompare(b));
  }, [cloudPresets, localPresets, colorCatalog]);

  const baseAvailableMaterials = useMemo(() => {
    const catalogMaterials = colorCatalog
      .map(entry => entry.material?.trim())
      .filter((material): material is string => !!material);
    const materialSet = new Set<string>([...MATERIALS, ...catalogMaterials]);
    return Array.from(materialSet).sort((a, b) => a.localeCompare(b));
  }, [colorCatalog]);

  const brandMaterialPairs = useMemo(() => {
    const pairs: Array<{ brand: string; material: string }> = [];

    for (const entry of colorCatalog) {
      const brand = entry.manufacturer?.trim();
      const material = entry.material?.trim();
      if (brand && material) pairs.push({ brand, material });
    }

    for (const preset of cloudPresets) {
      const parsed = parsePresetName(preset.name);
      if (parsed.brand && parsed.material) {
        pairs.push({ brand: parsed.brand, material: parsed.material });
      }
    }

    for (const preset of localPresets) {
      const parsed = parsePresetName(preset.name);
      const brand = preset.filament_vendor?.trim() || parsed.brand;
      const material = parsed.material;
      if (brand && material) {
        pairs.push({ brand, material });
      }
    }

    return pairs;
  }, [cloudPresets, colorCatalog, localPresets]);

  const brandToMaterials = useMemo(() => {
    const map = new Map<string, Set<string>>();
    for (const pair of brandMaterialPairs) {
      const brandKey = pair.brand.toLowerCase();
      const materialKey = pair.material.toLowerCase();
      if (!map.has(brandKey)) map.set(brandKey, new Set());
      map.get(brandKey)!.add(materialKey);
    }
    return map;
  }, [brandMaterialPairs]);

  const materialToBrands = useMemo(() => {
    const map = new Map<string, Set<string>>();
    for (const pair of brandMaterialPairs) {
      const brandKey = pair.brand.toLowerCase();
      const materialKey = pair.material.toLowerCase();
      if (!map.has(materialKey)) map.set(materialKey, new Set());
      map.get(materialKey)!.add(brandKey);
    }
    return map;
  }, [brandMaterialPairs]);

  // Pairs the catalog and the slicer presets know about are *suggested*, never
  // used to hide the rest (#1905). Elegoo is catalogued for PLA only, so
  // filtering made a real product — Elegoo ASA — look impossible to enter. The
  // spool's own current value is always present in its own dropdown, whatever
  // the catalog thinks of it.
  const suggestedBrands = useMemo(() => {
    if (!formData.material) return [];
    const brandKeys = materialToBrands.get(formData.material.toLowerCase());
    if (!brandKeys || brandKeys.size === 0) return [];
    return baseAvailableBrands.filter((brand) => brandKeys.has(brand.toLowerCase()));
  }, [baseAvailableBrands, formData.material, materialToBrands]);

  const suggestedMaterials = useMemo(() => {
    if (!formData.brand) return [];
    const materialKeys = brandToMaterials.get(formData.brand.toLowerCase());
    if (!materialKeys || materialKeys.size === 0) return [];
    return baseAvailableMaterials.filter((material) => materialKeys.has(material.toLowerCase()));
  }, [baseAvailableMaterials, formData.brand, brandToMaterials]);

  const availableBrands = useMemo(() => {
    const own = formData.brand?.trim();
    if (!own || baseAvailableBrands.some((b) => b.toLowerCase() === own.toLowerCase())) {
      return baseAvailableBrands;
    }
    return [own, ...baseAvailableBrands];
  }, [baseAvailableBrands, formData.brand]);

  const availableMaterials = useMemo(() => {
    const own = formData.material?.trim();
    if (!own || baseAvailableMaterials.some((m) => m.toLowerCase() === own.toLowerCase())) {
      return baseAvailableMaterials;
    }
    return [own, ...baseAvailableMaterials];
  }, [baseAvailableMaterials, formData.material]);

  // Reset form when modal opens/closes or another spool is opened. A tag move
  // refreshes this spool (upstream #3658): the edits made in the same open
  // dialog stay.
  const editingKey = useRef<string | null>(null);
  useEffect(() => {
    if (!isOpen) editingKey.current = null;
    if (isOpen) {
      const key = `${resolvedMode}-${spool?.id ?? ''}-${spoolmanMode}`;
      if (editingKey.current === key) return;
      editingKey.current = key;
      let rememberedTare = false;
      if (spool) {
        setFormData({
          material: spool.material || '',
          subtype: spool.subtype || '',
          brand: spool.brand || '',
          // ``color_name_is_synthesized`` is True when the backend fell back
          // to ``subtype`` because nothing real was stored. Leaving the input
          // blank in that case prevents round-tripping the synth value back
          // as if the user had set it. Upstream Bambuddy #1319 / #1357.
          color_name: spool.color_name_is_synthesized ? '' : (spool.color_name || ''),
          rgba: spool.rgba || '808080FF',
          label_weight: spool.label_weight || 1000,
          // 0 g is a real tare — only a missing value takes the default.
          core_weight: spool.core_weight ?? 250,
          core_weight_catalog_id: spool.core_weight_catalog_id ?? null,
          weight_used: isCopying ? 0 : spool.weight_used || 0,
          slicer_filament: spool.slicer_filament || '',
          filament_family_id: spool.filament_family_id || '',
          note: spool.note || '',
          cost_per_kg: spool.cost_per_kg ?? null,
          // Trim to yyyy-mm-dd for the <input type="date"> control; ISO
          // timestamps from the server would otherwise be rejected.
          purchase_date: spool.purchase_date ? spool.purchase_date.slice(0, 10) : '',
          filament_diameter: spool.filament_diameter || '1.75',
          lot: spool.lot != null ? String(spool.lot) : '',
          auto_increment_lot: false,
          extra_colors: spool.extra_colors || '',
          effect_type: spool.effect_type || '',
          category: spool.category || '',
          low_stock_threshold_pct: spool.low_stock_threshold_pct != null ? String(spool.low_stock_threshold_pct) : '',
          location_id: spool.location_id ?? null,
          purchase_location: spool.purchase_location || '',
          material_number: spool.material_number || '',
          last_dried_at: (() => {
            const dried = isCopying ? null : parseUTCDate(spool.last_dried_at);
            return dried ? toDateTimeLocalValue(dried) : '';
          })(),
          spoolman_filament_id: null,
        });
        setPickedFamily(undefined);
        const ownMin = spool.nozzle_temp_min != null ? String(spool.nozzle_temp_min) : '';
        const ownMax = spool.nozzle_temp_max != null ? String(spool.nozzle_temp_max) : '';
        setNozzleTemps(ownMin || ownMax ? { min: ownMin, max: ownMax, source: 'own' } : emptyNozzleTemps);
        // An edited or copied spool's filament is not a pick: its range is its own.
        rangeSeed.current = { expected: spool.filament_family_id || spool.slicer_filament || '', lookup: false };
        setLastApplied(null);
        setPendingLast(null);
        setLastPresetName('');

        // Load K-profiles for this spool
        if (spool.k_profiles && spool.k_profiles.length > 0) {
          const profileKeys = new Set<string>();
          for (const p of spool.k_profiles) {
            if (p.cali_idx !== null && p.cali_idx !== undefined) {
              profileKeys.add(profileSelectionKey(p.printer_id, p.cali_idx, p.extruder, p.nozzle_diameter, p.nozzle_type));
            }
          }
          setSelectedProfiles(profileKeys);
        } else {
          setSelectedProfiles(new Set());
        }
      } else {
        // Add Spool starts from the last spool created (upstream #3619).
        const last = isCreating ? loadLastSpool(spoolmanMode ? 'spoolman' : 'builtin') : null;
        const family = last?.filament_family_id ?? '';
        const start: SpoolFormData = last ? {
          ...defaultFormData,
          brand: last.brand ?? '',
          material: last.material ?? '',
          subtype: last.subtype ?? '',
          filament_family_id: family,
          slicer_filament: last.slicer_filament ?? family,
          label_weight: last.label_weight ?? defaultFormData.label_weight,
          core_weight: last.core_weight ?? defaultFormData.core_weight,
          cost_per_kg: last.cost_per_kg ?? null,
          category: last.category ?? '',
        } : defaultFormData;
        setFormData(start);
        setPickedFamily(undefined);
        setLastPresetName(last && (start.filament_family_id || start.slicer_filament) ? last.slicer_filament_name ?? '' : '');
        // An empty name still shows the hint, with a plain label.
        setLastApplied(last ? [last.brand, last.material, last.subtype].filter(Boolean).join(' ') : null);
        setPendingLast(last);
        rememberedTare = last?.core_weight !== undefined;
        // A new spool starts with no range; the filament it is given fills it
        // in, a remembered one too.
        setNozzleTemps(emptyNozzleTemps);
        rangeSeed.current = { expected: start.filament_family_id || start.slicer_filament, lookup: true };
        setSelectedProfiles(new Set());
      }
      // Every open starts with one spool: a copy opened after a quick add must
      // not inherit its count.
      setQuickAdd(false);
      setQuantity(1);
      setErrors({});
      setNozzleTempsError(null);
      setActiveTab('filament');
      setWeightTouched(false);
      setUnlockWeight(false);
      // A remembered tare on a Spoolman create is sent like a chosen one.
      setCoreWeightTouched(spoolmanMode && rememberedTare);
      tareFromMemory.current = spoolmanMode && rememberedTare;
      setLocationIdTouched(false);
      setLastDriedTouched(false);
    } else {
      // Closed: nothing remembered lingers into the next open.
      setLastApplied(null);
      setPendingLast(null);
      setLastPresetName('');
      tareFromMemory.current = false;
    }
    // filamentOptions is read for its value at open time (the initial preset
  }, [isOpen, spool, resolvedMode, isCopying, isCreating, spoolmanMode]);

  // Put the remembered records on the form once their lists have loaded, and
  // only if they still exist (upstream #3619). What the user already set wins.
  useEffect(() => {
    if (!isOpen || !isCreating || !pendingLast) return;
    const rest: LastSpool = { ...pendingLast };
    let changed = false;
    if (rest.location_id != null && locationsLoaded) {
      const id = rest.location_id;
      if (!locationIdTouched && storageLocations.some((l) => l.id === id)) {
        setFormData((prev) => (prev.location_id == null ? { ...prev, location_id: id } : prev));
      }
      delete rest.location_id;
      changed = true;
    }
    if (rest.core_weight_catalog_id != null && catalogLoaded) {
      const id = rest.core_weight_catalog_id;
      const entry = spoolCatalog.find((c) => c.id === id);
      // Only while it still describes the remembered tare: otherwise the
      // weight picker would swap it anyway.
      if (entry) {
        setFormData((prev) => (prev.core_weight_catalog_id == null && prev.core_weight === entry.weight
          ? { ...prev, core_weight_catalog_id: id }
          : prev));
      }
      delete rest.core_weight_catalog_id;
      changed = true;
    }
    if (changed) setPendingLast(rest);
  }, [isOpen, isCreating, pendingLast, locationsLoaded, catalogLoaded, storageLocations, spoolCatalog, locationIdTouched]);

  // The spool's 3DFP link (upstream #2981). A copy keeps it: it names the product.
  useEffect(() => {
    if (!isOpen) return;
    setThreedfpFilamentId(null);
    threedfpFilamentIdRef.current = null;
    threedfpTouchedRef.current = false;
    if (!spool) return;
    let cancelled = false;
    api
      .getThreedfpSpoolLink(spoolmanMode ? 'spoolman' : 'inventory', spool.id)
      .then((link) => {
        // A lookup made before this answered is the person's choice.
        if (!cancelled && !threedfpTouchedRef.current) {
          threedfpFilamentIdRef.current = link.filament_id;
          setThreedfpFilamentId(link.filament_id);
        }
      })
      .catch((err) => console.error('Failed to load the 3D Filament Profiles link:', err));
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isOpen, spool?.id, spoolmanMode]);

  // «Clear» on the last-spool hint: back to an empty Add Spool.
  const clearLastSpool = () => {
    setFormData(defaultFormData);
    setPickedFamily(undefined);
    setLastPresetName('');
    setLocationIdTouched(false);
    setCoreWeightTouched(false);
    tareFromMemory.current = false;
    setPendingLast(null);
    setLastApplied(null);
    setErrors({});
  };

  // Legacy rows may have storage_location text but no location_id yet — link when catalog loads.
  useEffect(() => {
    if (!isOpen || !spool || locationIdTouched || formData.location_id != null) return;
    const legacy = spool.storage_location?.trim();
    if (!legacy || storageLocations.length === 0) return;
    const match = storageLocations.find((l) => l.name.toLowerCase() === legacy.toLowerCase());
    if (match) {
      setFormData((prev) => (prev.location_id === match.id ? prev : { ...prev, location_id: match.id }));
    }
  }, [isOpen, spool, storageLocations, formData.location_id, locationIdTouched]);

  // Fill the nozzle range in from the chosen filament (upstream #3769). Only for a
  // filament picked in this dialog, or a new spool's: the range of an existing
  // spool that is merely opened stays as it is. It fills only what nobody has
  // set, so a range the user typed or the spool already had is never replaced;
  // and it is not saved unless it is still there on save (nozzleTempsPayload).
  const presetForRange = formData.filament_family_id || formData.slicer_filament;
  useEffect(() => {
    if (!isOpen || spoolmanMode) return;
    const seed = rangeSeed.current;
    if (seed) {
      // The form still shows the previous spool until its own load has rendered.
      if (presetForRange !== seed.expected) return;
      rangeSeed.current = null;
      presetRangeFor.current = seed.lookup ? '' : seed.expected;
    }
    if (presetForRange === presetRangeFor.current) return;
    presetRangeFor.current = presetForRange;
    // The previous filament's range is not this one's: drop it now, not when the
    // lookup answers, so it is gone if that is slow or fails. A range that was
    // typed or came with the spool stays.
    setNozzleTemps((prev) => (prev.source === 'preset' ? emptyNozzleTemps : prev));
    if (!presetForRange) return;
    let cancelled = false;
    api.getPresetNozzleRange(presetForRange).then((range) => {
      if (cancelled) return;
      setNozzleTemps((prev) => {
        if (prev.source !== 'none' && prev.source !== 'preset') return prev;
        if (range.nozzle_temp_min == null || range.nozzle_temp_max == null) return prev;
        return { min: String(range.nozzle_temp_min), max: String(range.nozzle_temp_max), source: 'preset' };
      });
    }).catch(() => {
      // No range is not an error: the field stays as it is.
    });
    return () => { cancelled = true; };
  }, [isOpen, spoolmanMode, presetForRange]);

  // Expand all printers in PA profile section when calibrations are available
  useEffect(() => {
    if (isOpen && resolvedCalibrations.length > 0) {
      setExpandedPrinters(new Set(resolvedCalibrations.map(p => String(p.printer.id))));
    }
  }, [isOpen, resolvedCalibrations]);

  // Update field helper
  const updateField = <K extends keyof SpoolFormData>(key: K, value: SpoolFormData[K]) => {
    const isLinkedField = SPOOLMAN_LINKED_FIELDS.has(key);
    if (spoolmanMode && isLinkedField && formData.spoolman_filament_id !== null) {
      showToast(t('inventory.spoolmanFilamentUnlinked'), 'info');
    }
    setFormData(prev => ({
      ...prev,
      [key]: value,
      ...(spoolmanMode && isLinkedField && prev.spoolman_filament_id !== null
        ? { spoolman_filament_id: null }
        : {}),
    }));
    if (key === 'weight_used') {
      setWeightTouched(true);
      // A weight entered now is a new hand measurement: it locks again.
      setUnlockWeight(false);
    }
    if (key === 'core_weight') {
      setCoreWeightTouched(true);
      // Set in this form: the user's, whatever filament is picked afterwards.
      tareFromMemory.current = false;
    }
    if (key === 'location_id') setLocationIdTouched(true);
    if (key === 'last_dried_at') setLastDriedTouched(true);
    if (errors[key]) {
      setErrors(prev => ({ ...prev, [key]: undefined }));
    }
  };

  // Prefill form from a Spoolman filament catalog entry
  // subtype extraction mirrors _spoolman_helpers.py logic
  const handleFilamentSelect = (filament: SpoolmanFilamentEntry) => {
    const material = filament.material || '';
    const name = filament.name || '';
    const subtype = material && name.startsWith(material) ? name.slice(material.length).trim() : name;
    const rawHex = (filament.color_hex ?? '').replace('#', '').toUpperCase();
    // Guard against short/malformed hex values — 6 chars (RRGGBB), or 8 when the
    // filament is translucent and carries its own alpha (#2912). Rejecting 8
    // prefilled a clear filament picked from the Spoolman catalogue as 808080FF.
    const colorHex = /^[0-9A-F]{6}(?:[0-9A-F]{2})?$/.test(rawHex) ? rawHex : '808080';
    const prefillRgba = colorHex.length === 8 ? colorHex : `${colorHex}FF`;
    // A tare that only came from memory belonged to the last spool (upstream
    // #3619). Sent with the create it would override the picked filament's own
    // tare, so it is released: an untouched tare is not sent. One the user set
    // in this form stays.
    const releaseTare = tareFromMemory.current;
    if (releaseTare) {
      tareFromMemory.current = false;
      setCoreWeightTouched(false);
    }
    setFormData(prev => ({
      ...prev,
      spoolman_filament_id: filament.id,
      material,
      subtype,
      brand: filament.vendor?.name || '',
      rgba: prefillRgba,
      color_name: filament.color_name || '',
      label_weight: filament.weight ?? prev.label_weight,
      ...(releaseTare
        ? { core_weight: defaultFormData.core_weight, core_weight_catalog_id: defaultFormData.core_weight_catalog_id }
        : {}),
    }));
    showToast(t('inventory.spoolmanFilamentSelected'), 'success');
  };

  const linkThreedfp = (filamentId: number | null) => {
    threedfpTouchedRef.current = true;
    threedfpFilamentIdRef.current = filamentId;
    setThreedfpFilamentId(filamentId);
  };

  // Fill the form from a 3D Filament Profiles filament (upstream #2981) and link
  // the spool to it. The preset is filled only when the spool has none, and
  // only by its identity: 3DFP's ``bambu_filament_id`` must be a family of our
  // catalogue (for other brands 3DFP gives the generic one, GFL99 for PLA, and
  // a preset the person chose is more specific than that).
  const applyThreedfp = async (filament: ThreeDfpFilament) => {
    const presetId = filament.bambu_filament_id;
    let family: FilamentFamily | null = null;
    if (presetId && !formData.filament_family_id && !formData.slicer_filament) {
      try {
        family = (await api.getFilamentFamilies(presetId, 200)).find((f) => f.filament_id === presetId) ?? null;
      } catch {
        family = null;
      }
    }
    if (spoolmanMode && formData.spoolman_filament_id !== null) {
      showToast(t('inventory.spoolmanFilamentUnlinked'), 'info');
    }
    setFormData((prev) => ({
      ...prev,
      ...(filament.brand_name ? { brand: filament.brand_name } : {}),
      ...(filament.material ? { material: filament.material } : {}),
      subtype: filament.material_type ?? '',
      ...(filament.color ? { color_name: filament.color } : {}),
      ...(filament.rgb ? { rgba: `${filament.rgb.slice(1).toUpperCase()}FF`, extra_colors: '', effect_type: '' } : {}),
      ...(filament.nominal_weight ? { label_weight: Math.round(filament.nominal_weight) } : {}),
      ...(filament.spool_weight ? { core_weight: Math.round(filament.spool_weight), core_weight_catalog_id: null } : {}),
      ...(family ? { filament_family_id: family.filament_id, slicer_filament: family.filament_id } : {}),
      // A different product than the Spoolman catalogue entry picked before.
      ...(spoolmanMode ? { spoolman_filament_id: null } : {}),
    }));
    if (family) setPickedFamily(family);
    if (filament.spool_weight) setCoreWeightTouched(true);
    setErrors({});
    linkThreedfp(filament.id);
    showToast(t('inventory.threedfp.applied'), 'success');
  };

  // The 3DFP link (upstream #2981): saved when changed, and on a copy, which
  // carries the link of the spool it was copied from.
  const saveThreedfpLink = async (spoolId: number): Promise<boolean> => {
    const filamentId = threedfpFilamentIdRef.current;
    if (!threedfpTouchedRef.current && !(isCopying && filamentId !== null)) return true;
    // Nothing to remove on a spool that was just created.
    if (!isEditing && filamentId === null) return true;
    try {
      await api.setThreedfpSpoolLink(spoolmanMode ? 'spoolman' : 'inventory', spoolId, filamentId);
      return true;
    } catch (err) {
      console.error('SpoolFormModal.saveThreedfpLink failed:', err);
      showToast(t('inventory.threedfp.linkSaveFailed'), 'error');
      return false;
    }
  };

  // Handle color selection
  const handleColorUsed = (color: ColorPreset) => {
    setRecentColors(prev => saveRecentColor(color, prev));
  };

  // Remember the spool just created for the next Add Spool (upstream #3619).
  const rememberCreatedSpool = () => {
    const snapshot = rememberOnCreate.current;
    rememberOnCreate.current = null;
    if (snapshot) saveLastSpool(spoolmanMode ? 'spoolman' : 'builtin', snapshot);
  };

  // Mutations – dispatch to Spoolman proxy or local inventory based on mode
  const createMutation = useMutation({
    mutationFn: (data: Record<string, unknown>) =>
      spoolmanMode
        ? api.createSpoolmanInventorySpool(data as Parameters<typeof api.createSpoolmanInventorySpool>[0])
        : api.createSpool(data as Parameters<typeof api.createSpool>[0]),
    onSuccess: async (newSpool) => {
      rememberCreatedSpool();
      if (newSpool?.id) {
        const ok = await saveKProfiles(newSpool.id);
        if (!ok) return;
        if (!(await saveThreedfpLink(newSpool.id))) return;
      }
      await refreshSpoolQueries();
      if (onSpoolsCreated) onSpoolsCreated([newSpool]);
      showToast(t('inventory.spoolCreated'), 'success');
      if (newSpool?.id) labelAfterSave.printFor([newSpool.id]);
      onClose();
    },
    onError: (error: Error) => {
      if (error instanceof ApiError && error.status === 503) {
        showToast(t('inventory.spoolmanUnreachable'), 'error');
      } else {
        // The server names the reason (a refused family id, a bad colour
        // value); a bare "save failed" hid `unknown filament family` for a
        // whole release (2026-09-04).
        showToast(error.message || t('inventory.saveFailed'), 'error');
      }
    },
  });

  const bulkCreateMutation = useMutation<
    SpoolmanBulkCreateResult | InventorySpool[],
    Error,
    { data: Record<string, unknown>; qty: number; autoIncLot: boolean }
  >({
    mutationFn: ({ data, qty, autoIncLot }) =>
      spoolmanMode
        ? api.bulkCreateSpoolmanInventorySpools(data as Parameters<typeof api.bulkCreateSpoolmanInventorySpools>[0], qty)
        : api.bulkCreateSpools(data as Parameters<typeof api.bulkCreateSpools>[0], qty, autoIncLot),
    onSuccess: async (result) => {
      // Spoolman bulk-create returns SpoolmanBulkCreateResult (207); local returns InventorySpool[].
      const spoolmanResult = (spoolmanMode && !Array.isArray(result) && 'created' in result)
        ? (result as unknown as SpoolmanBulkCreateResult)
        : null;
      const createdSpools: InventorySpool[] = spoolmanResult
        ? spoolmanResult.created
        : (result as InventorySpool[]);
      if (createdSpools.length > 0) rememberCreatedSpool();


      // A failed write keeps the modal open, as on a single create: every copy
      // gets the profiles the user saw on screen, and a silent failure would
      // leave one without them.
      let allSaved = true;
      if (selectedProfiles.size > 0) {
        for (const s of createdSpools) {
          if (!(await saveKProfiles(s.id))) allSaved = false;
        }
      }
      // Every copy is the same product, so every copy gets the 3DFP link.
      for (const s of createdSpools) {
        await saveThreedfpLink(s.id);
      }
      await refreshSpoolQueries();
      if (!allSaved) return;
      if (onSpoolsCreated) onSpoolsCreated(createdSpools);
      if (spoolmanResult && spoolmanResult.failed_count > 0) {
        showToast(
          t('inventory.spoolsPartiallyCreated', {
            created: createdSpools.length,
            total: spoolmanResult.requested_count,
          }),
          'warning',
        );
      } else {
        showToast(t('inventory.spoolsCreated', { count: createdSpools.length }), 'success');
      }
      labelAfterSave.printFor(createdSpools.map((s) => s.id));
      onClose();
    },
    onError: (error: Error) => {
      if (error instanceof ApiError && error.status === 503) {
        showToast(t('inventory.spoolmanUnreachable'), 'error');
      } else {
        // The server names the reason (a refused family id, a bad colour
        // value); a bare "save failed" hid `unknown filament family` for a
        // whole release (2026-09-04).
        showToast(error.message || t('inventory.saveFailed'), 'error');
      }
    },
  });

  const updateMutation = useMutation({
    mutationFn: (data: Record<string, unknown>) =>
      spoolmanMode
        ? api.updateSpoolmanInventorySpool(spool!.id, data as Parameters<typeof api.updateSpoolmanInventorySpool>[1])
        : api.updateSpool(spool!.id, data as Parameters<typeof api.updateSpool>[1], labelKey),
    onSuccess: async () => {
      if (spool?.id) {
        const ok = await saveKProfiles(spool.id);
        if (!ok) return;
        if (!(await saveThreedfpLink(spool.id))) return;
      }
      await refreshSpoolQueries();
      showToast(t('inventory.spoolUpdated'), 'success');
      onClose();
    },
    onError: (error: Error) => {
      if (error instanceof ApiError && error.status === 503) {
        showToast(t('inventory.spoolmanUnreachable'), 'error');
      } else {
        // The server names the reason (a refused family id, a bad colour
        // value); a bare "save failed" hid `unknown filament family` for a
        // whole release (2026-09-04).
        showToast(error.message || t('inventory.saveFailed'), 'error');
      }
    },
  });

  const deleteTagMutation = useMutation({
    mutationFn: () => {
      if (spoolmanMode) {
        return api.updateSpoolmanInventorySpool(spool!.id, CLEAR_TAG_PAYLOAD as Parameters<typeof api.updateSpoolmanInventorySpool>[1]);
      }
      return api.updateSpool(spool!.id, CLEAR_TAG_PAYLOAD as Parameters<typeof api.updateSpool>[1], labelKey);
    },
    onSuccess: async () => {
      await refreshSpoolQueries();
      showToast(t('inventory.rfidCleared', 'RFID tag cleared'), 'success');
      onClose();
    },
    onError: (error: Error) => {
      if (error instanceof ApiError && error.status === 503) {
        showToast(t('inventory.spoolmanUnreachable'), 'error');
      } else {
        showToast(t('inventory.tagClearFailed'), 'error');
      }
    },
  });

  // Fetch assignment for this spool (to show Unassign button). In Spoolman
  // mode the slot assignment lives in ``spoolman_slot_assignments`` keyed
  // by ``spoolman_spool_id``, not in the legacy ``spool_assignments`` table
  // — upstream Bambuddy #1336 was the resulting "Unassign button is always
  // disabled in Spoolman mode" report.
  const { data: assignments, isSuccess: assignmentsReady } = useQuery({
    queryKey: ['spool-assignments'],
    queryFn: () => api.getAssignments(),
    enabled: isOpen && isEditing && !spoolmanMode,
  });
  // Built-in inventory, read from the status every door asks: Move Tag is its action only.
  const { data: spoolmanStatus } = useQuery({
    queryKey: ['spoolman-status'],
    queryFn: api.getSpoolmanStatus,
    staleTime: 60 * 1000,
    enabled: isOpen && isEditing && !spoolmanMode,
  });
  const { data: spoolmanSlotAssignments } = useQuery({
    queryKey: ['spoolman-slot-assignments', 'all'],
    queryFn: () => api.getSpoolmanSlotAssignments(),
    enabled: isOpen && isEditing && spoolmanMode,
  });

  // B.8 — server-side distinct active categories; no full spool ORM list.
  const { data: categoryFacets } = useQuery({
    queryKey: ['inventory-spools', 'facets', 'active'],
    queryFn: () => api.getSpoolFacets('active'),
    enabled: isOpen && hasPermission('inventory:read'),
  });
  const knownCategories = categoryFacets?.categories ?? [];
  const knownMaterialNumbers = categoryFacets?.material_numbers ?? [];

  // Resolve a legacy P-preset's family (via cloud base_id) so an old-style
  // spool derives its filament_family_id at submit. Shares the react-query
  // cache key with PAProfileSection, so the detail is fetched at most once.
  const resolveCloudDetailQuery = useQuery({
    queryKey: ['cloud-setting-detail', formData.slicer_filament],
    queryFn: () => api.getCloudSettingDetail(formData.slicer_filament!),
    enabled:
      !!formData.slicer_filament
      && !normalizeSlicerCodeToFilamentId(formData.slicer_filament)
      && formData.slicer_filament.startsWith('P'),
    staleTime: 60_000,
  });
  const heldSlots = assignments?.filter(a => a.spool_id === spool?.id) ?? [];
  const spoolAssignment = (() => {
    if (!spool) return undefined;
    if (spoolmanMode) {
      return spoolmanSlotAssignments?.find(a => a.spoolman_spool_id === spool.id);
    }
    return heldSlots[0];
  })();
  const canMoveTag = !spoolmanMode && spoolmanStatus?.enabled === false && !movedTag && hasRfidTag(spool) &&
    hasPermission('inventory:read') && hasPermission('inventory:update') && hasPermission('inventory:view_assignments');

  const unassignMutation = useMutation({
    mutationFn: async () => {
      if (!spoolAssignment) throw new Error('No assignment');
      if (spoolmanMode) {
        if (!spool) throw new Error('No spool');
        await api.unassignSpoolmanSlot(spool.id);
        return;
      }
      await api.unassignSpool(
        spoolAssignment.printer_id, spoolAssignment.ams_id, spoolAssignment.tray_id,
        labelKey && spool ? { spoolId: spool.id, labelKey } : undefined,
      );
    },
    onSuccess: async () => {
      if (spoolmanMode) {
        await queryClient.invalidateQueries({ queryKey: ['spoolman-slot-assignments', 'all'] });
        await queryClient.invalidateQueries({ queryKey: ['spoolman-slot-assignments'] });
      } else {
        await queryClient.invalidateQueries({ queryKey: ['spool-assignments'] });
      }
      showToast(t('inventory.unassignSuccess', 'Spool unassigned'), 'success');
      onClose();
    },
    onError: (error: Error) => {
      showToast(error.message, 'error');
    },
  });

  // Save K-profiles for selected calibrations. Returns false if any error occurred.
  const saveKProfiles = async (spoolId: number): Promise<boolean> => {
    const saveApi = (id: number, profiles: SpoolKProfileInput[]) => spoolmanMode
      ? api.saveSpoolmanKProfiles(id, profiles)
      : api.saveSpoolKProfiles(id, profiles, isEditing ? labelKey : undefined);

    if (selectedProfiles.size === 0) {
      try {
        await saveApi(spoolId, []);
        return true;
      } catch (e) {
        console.error('Failed to save K-profiles:', e);
        showToast(t('inventory.kProfileSaveFailed'), 'warning');
        return false;
      }
    }

    const profiles: SpoolKProfileInput[] = [];
    let dropped = 0;
    for (const key of selectedProfiles) {
      const { printerId, extruder: extruderStr } = parseProfileSelectionKey(key);
      const extruder = extruderStr === 'null' ? 0 : parseInt(extruderStr);

      const pc = resolvedCalibrations.find(p => p.printer.id === printerId);
      if (pc) {
        // The whole key, not the index alone: the printer numbers its table
        // per nozzle, so index 3 exists once per diameter.
        const cal = pc.calibrations.find(c => calibrationSelectionKey(printerId, c) === key);
        if (cal) {
          profiles.push({
            printer_id: printerId,
            extruder,
            nozzle_diameter: cal.nozzle_diameter || '0.4',
            k_value: cal.k_value,
            name: cal.name || null,
            cali_idx: cal.cali_idx,
            setting_id: cal.setting_id || null,
          });
        } else {
          dropped++;
        }
      }
      // else: printer isn't in the active (non-archived) set — it was archived
      // or deleted after this K-profile was assigned. Skip it silently rather
      // than aborting the whole save; the stale association just isn't
      // re-persisted. (An offline non-archived printer is still counted as
      // `dropped` above, since its calibrations couldn't be loaded.)
    }

    if (dropped > 0) {
      console.error(`saveKProfiles: ${dropped} profile key(s) could not be resolved`, Array.from(selectedProfiles));
      showToast(t('inventory.kProfileSaveFailed'), 'warning');
      return false;
    }

    if (profiles.length > 0) {
      try {
        await saveApi(spoolId, profiles);
        return true;
      } catch (e) {
        console.error('Failed to save K-profiles:', e);
        showToast(t('inventory.kProfileSaveFailed'), 'warning');
        return false;
      }
    }

    return true;
  };

  // The tab can disappear under the operator (the same modal is reused for
  // the next spool, or for a Spoolman one), and a dead `activeTab` would
  // leave the body blank with no tab lit.
  useEffect(() => {
    if (!showUsageTab && activeTab === 'usage') setActiveTab('filament');
  }, [showUsageTab, activeTab]);

  if (!isOpen) return null;

  const setFamilyIdentity = (id: string | null, family: FilamentFamily | null) => {
    updateField('filament_family_id', id ?? '');
    updateField('slicer_filament', id ?? '');
    setPickedFamily(family);
  };

  const storedPresetName = spoolmanMode ? spool?.stored_slicer_filament_name : spool?.slicer_filament_name;
  const presetName = pickedFamily === undefined ? (storedPresetName ?? (lastPresetName || undefined)) : pickedFamily?.alias;
  const presetHint = presetName || formData.slicer_filament || undefined;

  const handleSubmit = () => {
    const validation = validateForm(formData, quickAdd, spoolmanMode, resolvedMode);
    if (!validation.isValid) {
      setErrors(validation.errors);
      if (validation.errors.filament_family_id || validation.errors.material || validation.errors.brand || validation.errors.subtype) {
        setActiveTab('filament');
      }
      return;
    }

    // A range the user typed or a picked filament filled in has to be a range
    // (upstream #3769). One that was only loaded with the spool is handed on as
    // stored. Quick Add hides the field, so it is neither checked nor sent there.
    if (!spoolmanMode && !quickAdd && (nozzleTemps.source === 'typed' || nozzleTemps.source === 'preset')) {
      const { error } = readNozzleTemps(nozzleTemps);
      if (error) {
        setNozzleTempsError(error);
        // The field is on the Filament Info tab.
        setActiveTab('filament');
        return;
      }
    }

    const presetCode = formData.slicer_filament || formData.filament_family_id || null;
    const data: Record<string, unknown> = {
      material: formData.material || null,
      subtype: formData.subtype || null,
      brand: formData.brand || null,
      color_name: formData.color_name || null,
      rgba: formData.rgba || null,
      label_weight: formData.label_weight,
      // Built-in: always. Spoolman: the spool's own tare, only when the
      // operator changed it, or a copy carries the source's OWN one — an
      // untouched save must not stamp an inherited figure onto the spool.
      ...(spoolmanMode
        ? (coreWeightTouched || (isCopying && spool?.core_weight_is_inherited === false)
          ? { core_weight: formData.core_weight }
          : {})
        : { core_weight: formData.core_weight, core_weight_catalog_id: formData.core_weight_catalog_id }),
      // An untouched edit leaves the stored preset alone. An explicit clear
      // sends null for the family and both legacy preset fields.
      ...(!isEditing || pickedFamily !== undefined ? {
        slicer_filament: presetCode,
        slicer_filament_name: presetName || null,
        filament_family_id:
          formData.filament_family_id
          || resolveTargetFilamentId(formData.slicer_filament, resolveCloudDetailQuery.data)
          || null,
      } : {}),
      // The nozzle range goes out only when the user typed it or picked a filament
      // that filled it in (upstream #3769). An update that sent it as null wiped
      // the one a tag, the API or an import had set (upstream #3768): an untouched
      // edit leaves it out and keeps it, a copy takes the source spool's. Spoolman
      // keeps it on the filament, which a copy shares anyway.
      ...nozzleTempsPayload(nozzleTemps, { isCopying, omit: spoolmanMode || quickAdd }),
      note: formData.note || null,
      cost_per_kg: formData.cost_per_kg,
      // Stamp date input as midnight UTC so the server stores a DATETIME
      // without inventing a timezone — the UI only ever shows the date part.
      purchase_date: formData.purchase_date ? `${formData.purchase_date}T00:00:00Z` : null,
      filament_diameter: formData.filament_diameter || '1.75',
      // Empty string → null; "0" is client-side blocked in the input
      // handler so we don't need a special case here.
      lot: formData.lot.trim() ? parseInt(formData.lot, 10) : null,
      // B.1 — gradient stops + effect (empty string → NULL).
      extra_colors: formData.extra_colors.trim() || null,
      effect_type: formData.effect_type || null,
      // B.8 — category + low-stock threshold override.
      category: formData.category.trim() || null,
      low_stock_threshold_pct: formData.low_stock_threshold_pct.trim()
        ? parseInt(formData.low_stock_threshold_pct, 10)
        : null,
      purchase_location: formData.purchase_location.trim() || null,
      // Spoolman's article number belongs to the filament and is edited there.
      ...(spoolmanMode ? {} : { material_number: formData.material_number.trim() || null }),
      ...(spoolmanMode ? { spoolman_filament_id: formData.spoolman_filament_id } : {}),
    };

    // Only send weight_used when creating or when explicitly changed by the user.
    // This prevents stale cached values from overwriting usage-tracker data.
    if (!isEditing || weightTouched) {
      data.weight_used = formData.weight_used;
    }
    // Releasing the hand-weight lock is its own explicit act, never a side
    // effect of another edit — and never together with a newly entered weight.
    if (isEditing && unlockWeight && !weightTouched) {
      data.weight_locked = false;
    }

    // Only send location_id when creating or when explicitly changed by the user.
    // Backend derives the denormalized storage_location string; omitting on an
    // untouched edit avoids stale overwrites of the Spoolman location field.
    if (!isEditing || locationIdTouched) {
      data.location_id = formData.location_id;
    }

    if (isEditing && lastDriedTouched) {
      data.last_dried_at = formData.last_dried_at ? new Date(formData.last_dried_at).toISOString() : null;
    }

    // Add Spool remembers what describes the product for the next one. A
    // record whose list had not loaded yet was never checked or put on the
    // form: what was remembered is kept instead of erased.
    rememberOnCreate.current = isCreating ? {
      brand: formData.brand,
      material: formData.material,
      subtype: formData.subtype,
      filament_family_id: formData.filament_family_id,
      slicer_filament: formData.slicer_filament,
      slicer_filament_name: formData.filament_family_id || formData.slicer_filament ? presetName ?? '' : '',
      label_weight: formData.label_weight,
      // A Spoolman tare nobody set is the filament's: not carried.
      core_weight: spoolmanMode && !coreWeightTouched ? undefined : formData.core_weight,
      core_weight_catalog_id: formData.core_weight_catalog_id
        ?? (pendingLast?.core_weight === formData.core_weight ? pendingLast?.core_weight_catalog_id ?? null : null),
      location_id: formData.location_id ?? (locationIdTouched ? null : pendingLast?.location_id ?? null),
      cost_per_kg: formData.cost_per_kg,
      category: formData.category.trim(),
    } : null;

    if (isEditing) {
      updateMutation.mutate(data);
    } else if (showQuantity && quantity > 1) {
      bulkCreateMutation.mutate({ data, qty: quantity, autoIncLot: formData.auto_increment_lot });
    } else {
      createMutation.mutate(data);
    }
  };

  const isPending = createMutation.isPending || bulkCreateMutation.isPending || updateMutation.isPending || deleteTagMutation.isPending || unassignMutation.isPending;

  return (
    // modal-body: panes
    <Modal
      onClose={onClose}
      labelledBy={headingId}
      size="xl"
      bodyClassName="flex flex-col"
      header={
        <h2 id={headingId} className="text-lg font-semibold text-white flex items-baseline gap-2">
          {isEditing ? t('inventory.editSpool') : isCopying ? t('inventory.copySpool') : t('inventory.addSpool')}
          {/* Spool ID in the header so operators can reference it in
              support tickets / Telegram chats without having to switch
              back to the inventory list (upstream Bambuddy #1385). */}
          {isEditing && spool && (
            <span className="text-sm font-mono text-bambu-gray">#{spool.id}</span>
          )}
        </h2>
      }
    >
      {/* Quick Add toggle — only when adding (not edit, not copy). Copy has its
          own Quantity field instead and names the count on the submit button,
          so N copies are never hidden behind the singular "Copy Spool" (upstream
          #3748); a copy keeps the source's details, so stock mode has nothing
          to drop there. The whole row is the switch: the label is far from the
          knob on a wide dialog, and clicking it should work. */}
      {!isEditing && !isCopying && (
        <button
          type="button"
          role="switch"
          aria-checked={quickAdd}
          onClick={() => {
            setQuickAdd(!quickAdd);
            if (!quickAdd) setActiveTab('filament');
          }}
          className="flex w-full items-center justify-between px-4 py-2 border-b border-bambu-dark-tertiary flex-shrink-0 text-left hover:bg-bambu-dark-tertiary/40 transition-colors"
        >
          <span className="flex items-center gap-2">
            <Zap className="w-4 h-4 text-amber-600 dark:text-amber-400" />
            <span className="text-sm text-white">{t('inventory.quickAdd')}</span>
          </span>
          <span
            aria-hidden="true"
            className={`relative inline-flex h-5 w-9 items-center rounded-full transition-colors ${
              quickAdd ? 'bg-bambu-green' : 'bg-bambu-dark-tertiary'
            }`}
          >
            <span
              className={`inline-block h-3.5 w-3.5 rounded-full bg-white transition-transform ${
                quickAdd ? 'translate-x-4' : 'translate-x-0.5'
              }`}
            />
          </span>
        </button>
      )}

      <PrintLabelAfterSaveRow state={labelAfterSave} />

      {/* Tabs */}
      <div className="flex border-b border-bambu-dark-tertiary flex-shrink-0">
        <button
          onClick={() => setActiveTab('filament')}
          className={`flex-1 px-4 py-2.5 text-sm font-medium flex items-center justify-center gap-2 transition-colors ${
            activeTab === 'filament'
              ? 'text-bambu-green border-b-2 border-bambu-green'
              : 'text-bambu-gray hover:text-white'
          }`}
        >
          <Palette className="w-4 h-4" />
          {t('inventory.filamentInfoTab')}
        </button>
        {!quickAdd && (
          <button
            onClick={() => setActiveTab('pa-profile')}
            className={`flex-1 px-4 py-2.5 text-sm font-medium flex items-center justify-center gap-2 transition-colors ${
              activeTab === 'pa-profile'
                ? 'text-bambu-green border-b-2 border-bambu-green'
                : 'text-bambu-gray hover:text-white'
            }`}
          >
            <Beaker className="w-4 h-4" />
            {t('inventory.paProfileTab')}
            {selectedProfileCount > 0 && (
              <span className="text-xs px-1.5 py-0.5 rounded-full bg-bambu-green/20 text-bambu-green">
                {selectedProfileCount}
              </span>
            )}
          </button>
        )}
        {showUsageTab && (
          <button
            onClick={() => setActiveTab('usage')}
            className={`flex-1 px-4 py-2.5 text-sm font-medium flex items-center justify-center gap-2 transition-colors ${
              activeTab === 'usage'
                ? 'text-bambu-green border-b-2 border-bambu-green'
                : 'text-bambu-gray hover:text-white'
            }`}
          >
            <History className="w-4 h-4" />
            {t('inventory.usageHistoryTab')}
          </button>
        )}
      </div>

      {/* Content */}
      <div className="p-4 overflow-y-auto flex-1" style={{ scrollbarGutter: 'stable' }}>
        {activeTab === 'filament' ? (
          <div className="space-y-4">
            {lastApplied !== null && isCreating && (
              <div className="flex flex-wrap items-center gap-x-2 gap-y-1 px-3 py-2 rounded-lg bg-bambu-dark border border-bambu-dark-tertiary text-sm text-bambu-gray">
                <span className="min-w-0 break-words">
                  {lastApplied ? t('inventory.lastUsed.hint', { name: lastApplied }) : t('inventory.lastUsed.hintPlain')}
                </span>
                <button
                  type="button"
                  onClick={clearLastSpool}
                  aria-label={t('inventory.lastUsed.clearLabel')}
                  className="text-bambu-green hover:underline"
                >
                  {t('inventory.lastUsed.clear')}
                </button>
              </div>
            )}
            {/* Spoolman Filament Catalog Picker — only when creating a spool in Spoolman mode */}
            {spoolmanMode && !isEditing && (
              <div>
                {filamentsError ? (
                  <p className="text-sm text-red-700 dark:text-red-400 px-1">{t('inventory.spoolmanCatalogLoadFailed')}</p>
                ) : (
                  <SpoolmanFilamentPicker
                    filaments={spoolmanFilaments}
                    isLoading={isLoadingFilaments}
                    selectedId={formData.spoolman_filament_id}
                    onSelect={handleFilamentSelect}
                  />
                )}
              </div>
            )}

            <ThreeDfpSection
              filamentId={threedfpFilamentId}
              onApply={(filament) => void applyThreedfp(filament)}
              onUnlink={() => linkThreedfp(null)}
            />

            {/* Filament Info Section */}
            <div>
              <h3 className="text-sm font-semibold text-bambu-gray uppercase tracking-wide mb-3">
                {t('inventory.filamentInfo')}
              </h3>
              <div className="mb-3">
                <label className="block text-sm font-medium text-bambu-gray mb-1">
                  {t('inventory.filamentFamily')}{detailsRequired && ' *'}
                </label>
                <FamilyPicker
                  value={formData.filament_family_id || null}
                  onChange={(id, family) => {
                    setFamilyIdentity(id, family);
                    // BS-style prefill: the family carries vendor + material.
                    if (family?.filament_type && !formData.material) {
                      updateField('material', family.filament_type);
                    }
                    if (family?.vendor && family.vendor !== 'Generic' && !formData.brand) {
                      updateField('brand', family.vendor);
                    }
                  }}
                  legacyHint={presetHint}
                  onCreateNew={() => setCreateFamilyOpen(true)}
                />
                <CreateFilamentFamilyModal
                  open={createFamilyOpen}
                  onClose={() => setCreateFamilyOpen(false)}
                  onCreated={(fid, alias) => {
                    // Synthetic row until the families query refetches — the
                    // submit path reads alias from here.
                    setFamilyIdentity(fid, {
                      filament_id: fid,
                      ecosystem: 'local',
                      alias,
                      vendor: null,
                      filament_type: null,
                      origin: 'authored',
                    });
                  }}
                />
                {errors.filament_family_id && (
                  <p className="mt-1 text-xs text-red-700 dark:text-red-400">{errors.filament_family_id}</p>
                )}
              </div>
              <FilamentSection
                formData={formData}
                updateField={updateField}
                availableBrands={availableBrands}
                availableMaterials={availableMaterials}
                suggestedBrands={suggestedBrands}
                suggestedMaterials={suggestedMaterials}
                detailsRequired={detailsRequired}
                quickAdd={quickAdd}
                showQuantity={showQuantity}
                quantity={quantity}
                onQuantityChange={setQuantity}
                errors={errors}
                nozzleTemps={spoolmanMode ? undefined : nozzleTemps}
                nozzleTempsError={nozzleTempsError}
                onNozzleTempsChange={(min, max) => {
                  setNozzleTemps({ min, max, source: 'typed' });
                  setNozzleTempsError(null);
                }}
              />
            </div>

            {/* Color Section */}
            <div>
              <h3 className="text-sm font-semibold text-bambu-gray uppercase tracking-wide mb-3">
                {t('inventory.color')}
              </h3>
              <ColorSection
                formData={formData}
                updateField={updateField}
                recentColors={recentColors}
                onColorUsed={handleColorUsed}
                catalogColors={colorCatalog}
              />
            </div>

            {/* Additional Section */}
            <div>
              <h3 className="text-sm font-semibold text-bambu-gray uppercase tracking-wide mb-3">
                {t('inventory.additional')}
              </h3>
              <AdditionalSection
                formData={formData}
                updateField={updateField}
                spoolCatalog={spoolCatalog}
                brand={formData.brand}
                catalogColors={colorCatalog}
                currencySymbol={currencySymbol}
                quickAdd={quickAdd}
                categories={knownCategories}
                materialNumbers={knownMaterialNumbers}
                availableLocations={storageLocations}
                showLastDried={isEditing}
                weightLocked={isEditing && !spoolmanMode && !!spool?.weight_locked && !weightTouched}
                unlockWeight={unlockWeight}
                onUnlockWeightChange={setUnlockWeight}
                onCreateLocation={async (name) => {
                  try {
                    const created = await api.createLocation({ name });
                    setStorageLocations((prev) => [...prev, { id: created.id, name: created.name }].sort((a, b) => a.name.localeCompare(b.name)));
                    await invalidateInventoryLocations(queryClient);
                    return { id: created.id, name: created.name };
                  } catch (e) {
                    // Surface the backend's actual error so the user can
                    // distinguish 409 duplicate / 400 validation / 500 from
                    // a generic "save failed" message.
                    console.error(e);
                    const message = e instanceof Error ? e.message : t('locations.saveFailed');
                    showToast(message || t('locations.saveFailed'), 'error');
                    return null;
                  }
                }}
                errors={errors}
                spoolmanMode={spoolmanMode}
              />
            </div>
          </div>
        ) : activeTab === 'usage' ? (
          spool && <SpoolUsageHistory spoolId={spool.id} spoolmanMode={spoolmanMode} />
        ) : (
          <PAProfileSection
            formData={formData}
            updateField={updateField}
            printersWithCalibrations={resolvedCalibrations}
            loading={calibrationsLoading}
            selectedProfiles={selectedProfiles}
            setSelectedProfiles={setSelectedProfiles}
            expandedPrinters={expandedPrinters}
            setExpandedPrinters={setExpandedPrinters}
          />
        )}
      </div>

      {/* Footer */}
      <div className="flex flex-wrap gap-2 p-4 border-t border-bambu-dark-tertiary flex-shrink-0">
        {isEditing && (
          <div className="flex flex-wrap gap-2 mr-auto">
            {/* Either identifier counts as "tagged": a Bambu Lab spool is linked by
                its 32-char tray UUID and has no tag_uid — in Spoolman mode that is
                every Bambu spool, since the tag is split by length. The payload
                clears both fields in both inventory modes (upstream #3109). */}
            <Button
              variant="secondary"
              onClick={() => deleteTagMutation.mutate()}
              disabled={isPending || movedTag || !(spool?.tag_uid || spool?.tray_uuid)}
            >
              <Tag className="w-4 h-4" />
              {t('inventory.clearRfid', 'Clear RFID Tag')}
            </Button>
            {canMoveTag && spool && (
              <Button
                variant="secondary"
                onClick={() => setMoveTarget({ holder: spool, assignments: heldSlots })}
                disabled={isPending || !assignmentsReady}
              >
                <Tag className="w-4 h-4" />
                {t('inventory.rfidLink.moveTagEllipsis')}
              </Button>
            )}
            <Button
              variant="secondary"
              onClick={() => unassignMutation.mutate()}
              disabled={isPending || !spoolAssignment}
            >
              <Unlink className="w-4 h-4" />
              {t('inventory.unassignSpool', 'Unassign')}
            </Button>
            {/* A spool in no slot can be put into one from here: pick the slot,
                then the usual assignment dialog takes over (AssignToSlotModal). */}
            {spool && !spoolAssignment && !spool.archived_at && (
              <Button variant="secondary" onClick={() => setShowAssignToSlot(true)} disabled={isPending}>
                <Link2 className="w-4 h-4" />
                {t('inventory.assignToSlot')}
              </Button>
            )}
          </div>
        )}
        <div className="flex gap-2 ml-auto">
        <Button variant="secondary" onClick={onClose}>
          {t('common.cancel')}
        </Button>
        <Button
          onClick={handleSubmit}
          disabled={isPending}
        >
          {isPending ? (
            <>
              <Loader2 className="w-4 h-4 animate-spin" />
              {t('common.saving')}
            </>
          ) : (
            <>
              <Save className="w-4 h-4" />
              {isEditing
                ? t('common.save')
                : isCopying
                  ? (quantity > 1 ? t('inventory.createCopies', { count: quantity }) : t('inventory.copySpool'))
                  : t('inventory.addSpool')}
            </>
          )}
        </Button>
        </div>
      </div>
      {showAssignToSlot && spool && (
        <AssignToSlotModal
          spool={{
            id: spool.id,
            displayName: formatSpoolDisplayName(spool, uiPreferences?.spool_display_template),
            source: spoolmanMode ? 'spoolman' : 'inventory',
            labelKey,
          }}
          spoolmanMode={spoolmanMode}
          onClose={() => setShowAssignToSlot(false)}
          onAssigned={() => {
            // The form's own «is it in a slot» reads — the assignment dialog
            // refreshes the lists it knows about.
            queryClient.invalidateQueries({ queryKey: ['spool-assignments'] });
            queryClient.invalidateQueries({ queryKey: ['spoolman-slot-assignments', 'all'] });
            refreshSpoolQueries();
          }}
        />
      )}
      {moveTarget && !spoolmanMode && (
        <LinkTagModal
          target={moveTarget}
          onClose={() => setMoveTarget(null)}
          onLinked={() => {
            setMovedTag(true);
            refreshSpoolQueries();
          }}
        />
      )}
    </Modal>
  );
}
