import React, { useState, useEffect, useCallback } from 'react';
import { nozzleIdLabel, rackHotendOf, rackPrintTool } from '../utils/kprofileHotend';
import { useQuery, useMutation } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { FamilyPicker } from './FamilyPicker';
import {
  Gauge,
  Loader2,
  RefreshCw,
  Printer,
  Plus,
  X,
  AlertCircle,
  WifiOff,
  Trash2,
  Search,
  Copy,
  Download,
  Upload,
  CheckSquare,
  StickyNote,
} from 'lucide-react';
import { SelectionBox } from './SelectionBox';
import { api, ApiError } from '../api/client';
import type { KProfile, KProfileCreate, KProfileDelete, Permission } from '../api/client';
import { Card, CardContent } from './Card';
import { Button } from './Button';
import { Modal } from './Modal';
import { isAnyModalOpen } from './modalStack';
import { useToast } from '../contexts/ToastContext';
import { useAuth } from '../contexts/AuthContext';
import { MAX_PA_K_VALUE, MIN_PA_K_VALUE, formatKForDisplay, isValidKValue } from '../utils/kValue';
import { Select } from './Select';

interface KProfileCardProps {
  profile: KProfile;
  onEdit: () => void;
  onCopy?: () => void;
  selectionMode?: boolean;
  isSelected?: boolean;
  onToggleSelect?: () => void;
  note?: string;  // Note text to display as preview
  // Whether this printer offers a Standard / High Flow choice at all (#1748).
  // When it does not, the card shows the diameter alone rather than an "S" the
  // firmware never reported and would discard.
  supportsFlowType?: boolean;
  // A direct rack under the "All" tab: Studio's "Nozzle ID" cell (R, the PrintTool, or N/A).
  showNozzleId?: boolean;
}


// Get flow type label from nozzle_id (e.g., "HH00-0.4" -> "HF", "HS00-0.4" -> "S").
const getFlowTypeLabel = (nozzleId: string) => {
  if (nozzleId.startsWith('HH')) return 'HF';  // High Flow
  return 'S';  // Standard Flow (default — see getNozzleTypePrefix)
};

// Extract nozzle type prefix from nozzle_id (e.g., "HH00-0.4" -> "HH00").
//
// Missing means **Standard**, not "unknown" (#1748). Most firmware omits the
// nozzle identity from the calibration table entirely, and BambuStudio reads
// that absence as Standard rather than refusing to answer — so a profile the
// printer sent no nozzle_id for is a Standard profile, and saying "not reported"
// instead would put a value in the dialog that cannot be saved.
//
// Whether the question is worth asking at all is a separate, per-printer
// question, answered by ``supports_flow_type`` on the K-profiles response — see
// ``printer_configs.supports_nozzle_flow_type``, which mirrors BS's own gate for
// this dialog. On a printer that does not offer the choice the field is not
// shown; on one that does, this is its default.
//
// ⚠️ Characters 2-3 are the nozzle MATERIAL, and every id generated today puts
// stainless ("00") there. Older BamDude versions wrote a diameter code into
// those two characters instead — "HH60" for a high-flow 0.8 — so profiles
// created by the calibration wizard before that was fixed still come back from
// the printer with a prefix matching none of the entries in the dropdown below,
// which left the field showing a selection nobody chose. The flow letter has
// always been in the same place, so keep it and put the material back. A
// well-formed id passes through this untouched.
const getNozzleTypePrefix = (nozzleId: string) => {
  const match = nozzleId.match(/^([A-Z]{2})\d{2}/);
  return match ? `${match[1]}00` : 'HS00';
};

// Extract filament name from profile name (e.g., "High Flow_Devil Design PLA Basic" -> "Devil Design PLA Basic")
const extractFilamentName = (profileName: string) => {
  // Profile names are formatted as "{Flow Type}_{Filament Name}" or "{Flow Type} {Filament Name}"
  // Remove common prefixes - check both underscore and space separators
  const prefixes = [
    'High Flow_', 'High Flow ',  // underscore or space
    'Standard_', 'Standard ',
    'HF_', 'HF ',
    'S_', 'S ',
  ];
  for (const prefix of prefixes) {
    if (profileName.startsWith(prefix)) {
      return profileName.slice(prefix.length);
    }
  }
  // If no prefix found, check for underscore separator
  const underscoreIdx = profileName.indexOf('_');
  if (underscoreIdx > 0) {
    return profileName.slice(underscoreIdx + 1);
  }
  return profileName;
};

function KProfileCard({ profile, onEdit, onCopy, selectionMode, isSelected, onToggleSelect, note, supportsFlowType, showNozzleId }: KProfileCardProps) {
  const { t } = useTranslation();
  // Diameter always; flow type only where the choice exists on this model (#1748).
  const flowType = supportsFlowType ? getFlowTypeLabel(profile.nozzle_id) : null;
  const diameter = profile.nozzle_diameter;

  const handleClick = () => {
    if (selectionMode && onToggleSelect) {
      onToggleSelect();
    } else {
      onEdit();
    }
  };

  return (
    <div className="flex items-center gap-2">
      {selectionMode && (
        <button
          onClick={onToggleSelect}
          className="text-bambu-gray hover:text-white transition-colors p-1"
        >
          {isSelected ? (
            <SelectionBox checked={true} className="w-4 h-4" />
          ) : (
            <SelectionBox checked={false} className="w-4 h-4" />
          )}
        </button>
      )}
      <button
        onClick={handleClick}
        className={`flex-1 text-left px-3 py-2 bg-bambu-dark rounded hover:bg-bambu-dark-tertiary transition-colors ${isSelected ? 'ring-1 ring-bambu-green' : ''}`}
      >
        <div className="flex items-center gap-2">
          <span className="text-bambu-green font-mono text-sm font-bold whitespace-nowrap">
            {formatKForDisplay(profile.k_value)}
          </span>
          {showNozzleId && (
            <span
              className="text-[10px] text-bambu-gray bg-bambu-dark-tertiary/60 rounded px-1 whitespace-nowrap"
              data-hint={profile.nozzle_sn || undefined}
              data-testid="kprofile-nozzle-id"
            >
              {`${t('kProfiles.nozzleId')} ${nozzleIdLabel(profile)}`}
            </span>
          )}
          <span className="text-white text-sm truncate flex-1" data-hint={profile.name}>
            {profile.name || t('kProfiles.unnamed')}
          </span>
          {note && (
            <span data-hint={t('kProfiles.hasNote')}>
              <StickyNote className="w-3 h-3 text-yellow-500" />
            </span>
          )}
          <span className="text-xs text-bambu-gray whitespace-nowrap">
            {flowType ? `${flowType} ${diameter}` : diameter}
          </span>
        </div>
        {note && (
          <div className="text-xs mt-0.5 truncate text-yellow-500/70" data-hint={note}>
            {t('kProfiles.notePrefix', { note: note.length > 50 ? note.substring(0, 50) + '...' : note })}
          </div>
        )}
      </button>
      {!selectionMode && onCopy && (
        <button
          onClick={(e) => {
            e.stopPropagation();
            onCopy();
          }}
          className="text-bambu-gray hover:text-white transition-colors p-1"
          aria-label={t('kProfiles.copyProfile')} data-hint={t('kProfiles.copyProfile')}
        >
          <Copy className="w-4 h-4" />
        </button>
      )}
    </div>
  );
}

interface KProfileModalProps {
  profile?: KProfile;
  printerId: number;
  nozzleDiameter: string;
  existingProfiles?: KProfile[];  // Existing profiles for filament selection
  builtinFilaments?: { filament_id: string; name: string }[];  // Filament ID → name lookup
  isDualNozzle?: boolean;  // Whether this is a dual-nozzle printer
  // Whether this model offers a Standard / High Flow choice (#1748). Not the
  // nozzle count — see printer_configs.supports_nozzle_flow_type.
  supportsFlowType?: boolean;
  initialNote?: string;  // Initial note value for the profile
  initialNoteKey?: number | null;  // Stable filament_calibration_id the note is stored under (m065)
  onClose: () => void;
  onSave: () => void;
  // Callback to save note. Profile is null for newly-created profiles
  // (the backend resolves via setting_id hint after the printer assigns one).
  onSaveNote?: (profile: KProfile | null, settingIdHint: string | undefined, note: string) => void;
  hasPermission: (permission: Permission) => boolean;
}

function KProfileModal({
  profile,
  printerId,
  nozzleDiameter,
  supportsFlowType,
  existingProfiles = [],
  builtinFilaments = [],
  isDualNozzle = false,
  initialNote = '',
  onClose,
  onSave,
  onSaveNote,
  hasPermission,
}: KProfileModalProps) {
  const { t } = useTranslation();
  const { showToast } = useToast();

  const [name, setName] = useState(profile?.name || '');
  const [kValue, setKValue] = useState(
    profile?.k_value ? formatKForDisplay(profile.k_value) : '0.020'
  );
  const [filamentId, setFilamentId] = useState(profile?.filament_id || '');
  // Split nozzle into type and diameter. Missing reads as Standard, which is
  // what BambuStudio does — see getNozzleTypePrefix (#1748).
  const [nozzleType, setNozzleType] = useState(
    profile?.nozzle_id ? getNozzleTypePrefix(profile.nozzle_id) : 'HS00'
  );
  const [modalDiameter, setModalDiameter] = useState(
    profile?.nozzle_diameter || nozzleDiameter
  );
  // For new profiles on dual-nozzle: allow selecting multiple extruders
  // For editing: use single extruder from the profile
  const [selectedExtruders, setSelectedExtruders] = useState<number[]>(
    profile ? [profile.extruder_id] : isDualNozzle ? [0, 1] : [0]  // Default: both extruders for new dual-nozzle profiles
  );
  const [isSyncing, setIsSyncing] = useState(false);
  const [savingProgress, setSavingProgress] = useState({ current: 0, total: 0 });
  const [note, setNote] = useState(initialNote);

  // Extract unique filaments from existing K-profiles on the printer
  // Use builtin filament table for accurate name resolution (filament_id → name)
  // Falls back to extracting from profile name for custom/unknown presets
  const knownFilaments = React.useMemo(() => {
    // Build lookup map from builtin filament names (includes cloud presets from parent)
    const builtinMap = new Map<string, string>();
    for (const bf of builtinFilaments) {
      builtinMap.set(bf.filament_id, bf.name);
    }

    const filamentMap = new Map<string, { id: string; name: string }>();
    for (const p of existingProfiles) {
      if (p.filament_id && !filamentMap.has(p.filament_id)) {
        // Prefer builtin name (accurate), fall back to extracting from profile name
        const builtinName = builtinMap.get(p.filament_id);
        const filamentName = builtinName || extractFilamentName(p.name || '');
        filamentMap.set(p.filament_id, {
          id: p.filament_id,
          name: filamentName || p.filament_id,
        });
      }
    }
    return Array.from(filamentMap.values()).sort((a, b) =>
      a.name.localeCompare(b.name)
    );
  }, [existingProfiles, builtinFilaments]);

  const saveMutation = useMutation({
    mutationFn: (data: KProfileCreate) => {
      console.log('[KProfile] Calling API...');
      return api.setKProfile(printerId, data);
    },
    onSuccess: (result) => {
      console.log('[KProfile] Save success:', result);
      // A write the printer never answered is "sent", not "saved" (upstream f45cc599f).
      if (result?.confirmed === false) showToast(t('kProfiles.toast.profileSentUnconfirmed'), 'warning');
      else showToast(t('kProfiles.toast.profileSaved'));
      // Save note if it changed (including clearing it). Parent resolves
      // the editing profile to its stable filament_calibration_id via the
      // listing endpoint's fc_id_by_cali_idx map (m065).
      if (onSaveNote && note !== initialNote) {
        onSaveNote(profile ?? null, profile?.setting_id ?? undefined, note);
      }
      // Show syncing indicator while printer processes the command
      setIsSyncing(true);
      // Add delay before closing to give printer time to process the save
      // onSave will trigger refetch in the parent component
      setTimeout(() => {
        setIsSyncing(false);
        onSave();
      }, 2500);
    },
    onError: (error: Error) => {
      console.error('[KProfile] Save error:', error);
      showToast(error.message, 'error');
      setIsSyncing(false);
    },
  });

  const deleteMutation = useMutation({
    mutationFn: (data: KProfileDelete) => {
      console.log('[KProfile] Deleting profile...');
      return api.deleteKProfile(printerId, data);
    },
    onSuccess: (result) => {
      console.log('[KProfile] Delete success:', result);
      if (result?.confirmed === false) showToast(t('kProfiles.toast.deleteSentUnconfirmed'), 'warning');
      else showToast(t('kProfiles.toast.profileDeleted'));
      // Show syncing indicator while printer processes the command
      setIsSyncing(true);
      // Add longer delay for delete - printer needs more time to process
      // before it can return the updated profile list
      setTimeout(() => {
        setIsSyncing(false);
        onClose();
      }, 4000);
    },
    onError: (error: Error) => {
      console.error('[KProfile] Delete error:', error);
      showToast(error.message, 'error');
      setIsSyncing(false);
    },
  });

  const [showDeleteConfirm, setShowDeleteConfirm] = useState(false);

  const handleDelete = () => {
    if (!profile) return;
    deleteMutation.mutate({
      slot_id: profile.slot_id,
      extruder_id: profile.extruder_id,
      nozzle_id: profile.nozzle_id,
      nozzle_diameter: profile.nozzle_diameter,
      filament_id: profile.filament_id,
      setting_id: profile.setting_id,
      ...rackHotendOf(profile),
    });
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();

    // Validate at least one extruder is selected for dual-nozzle
    if (isDualNozzle && !profile && selectedExtruders.length === 0) {
      showToast(t('kProfiles.toast.selectAtLeastOneExtruder'), 'error');
      return;
    }

    // BS refuses a K outside 0.0 … 2.0, both ends exclusive
    // (CalibUtils::validate_input_k_value). We had no bound at all, so a typo
    // was published to the printer and stored against the spool.
    if (!isValidKValue(kValue)) {
      showToast(
        t('kProfiles.toast.invalidKValue', { min: MIN_PA_K_VALUE.toFixed(1), max: MAX_PA_K_VALUE.toFixed(1) }),
        'error',
      );
      return;
    }

    // Format k_value to 6 decimal places for Bambu protocol
    const formattedKValue = parseFloat(kValue).toFixed(6);
    // Combine nozzle type and diameter into nozzle_id (e.g., "HH00-0.4").
    const nozzleId = `${nozzleType}-${modalDiameter}`;

    // For editing or single extruder: just save one profile
    if (profile || selectedExtruders.length === 1) {
      const payload = {
        name: name,
        k_value: formattedKValue,
        filament_id: filamentId,
        nozzle_id: nozzleId,
        nozzle_diameter: modalDiameter,
        extruder_id: profile ? profile.extruder_id : selectedExtruders[0],
        setting_id: profile?.setting_id,
        slot_id: profile?.slot_id ?? 0,
        // An edit keeps the row's own N (an automatic result carries one), as BS does.
        ...(profile ? { n_coef: profile.n_coef } : {}),
      };

      // Editing path: skip the printer write when no printer-relevant field
      // changed — saving the note alone shouldn't fire extrusion_cali_set
      // (which the printer treats as a profile modification + persists to
      // its own storage). Notes live in BamDude DB and propagate via the
      // note endpoint only.
      if (profile) {
        const printerSideUnchanged =
          name === (profile.name || '') &&
          parseFloat(formattedKValue) === parseFloat(profile.k_value || '0') &&
          filamentId === (profile.filament_id || '') &&
          nozzleId === (profile.nozzle_id || '') &&
          modalDiameter === (profile.nozzle_diameter || '');
        if (printerSideUnchanged) {
          if (onSaveNote && note !== initialNote) {
            onSaveNote(profile, profile.setting_id ?? undefined, note);
            showToast(t('kProfiles.toast.noteSaved'));
          }
          onSave();
          return;
        }
      }

      console.log('[KProfile] Saving profile:', payload);
      saveMutation.mutate(payload);
      return;
    }

    // For new profiles with multiple extruders: use batch endpoint
    setIsSyncing(true);
    setSavingProgress({ current: 1, total: selectedExtruders.length });

    // Build payload for all selected extruders
    const batchPayload = selectedExtruders.map(extruderId => ({
      name: name,
      k_value: formattedKValue,
      filament_id: filamentId,
      nozzle_id: nozzleId,
      nozzle_diameter: modalDiameter,
      extruder_id: extruderId,
      setting_id: undefined,
      slot_id: 0,
    }));

    console.log(`[KProfile] Saving ${batchPayload.length} profiles in batch:`, batchPayload);

    try {
      const batchResult = await api.setKProfilesBatch(printerId, batchPayload);
      if (batchResult?.confirmed === false) showToast(t('kProfiles.toast.profileSentUnconfirmed'), 'warning');
      else showToast(t('kProfiles.toast.profilesSaved', { count: selectedExtruders.length }));
      // Notes for freshly-created batch profiles can't attach reliably yet
      // — the printer hasn't returned the new cali_idx/setting_id, so the
      // backend has nothing to resolve. The user can attach a note after the
      // next refetch picks up the new profile.
    } catch (error) {
      console.error('[KProfile] Failed to save batch:', error);
      showToast(t('kProfiles.toast.failedToSaveBatch'), 'error');
      setIsSyncing(false);
      setSavingProgress({ current: 0, total: 0 });
      return;
    }

    setSavingProgress({ current: selectedExtruders.length, total: selectedExtruders.length });
    // Wait for final sync before closing
    // onSave will trigger refetch in the parent component
    setTimeout(() => {
      setIsSyncing(false);
      setSavingProgress({ current: 0, total: 0 });
      onSave();
    }, 3000);
  };

  return (
    <>
      {/* modal-body: layout */}
      <Modal
        onClose={onClose}
        title={profile ? t('kProfiles.modal.editTitle') : t('kProfiles.modal.addTitle')}
        closeDisabled={isSyncing}
        size="md"
      >
        {/* Syncing overlay */}
        {isSyncing && (
          <div className="absolute inset-0 bg-bambu-dark-secondary/90 flex flex-col items-center justify-center z-10 rounded-lg">
            <Loader2 className="w-8 h-8 text-bambu-green animate-spin mb-3" />
            <p className="text-white font-medium">
              {savingProgress.total > 1
                ? t('kProfiles.modal.savingExtruder', { current: savingProgress.current, total: savingProgress.total })
                : t('kProfiles.modal.syncing')}
            </p>
            <p className="text-bambu-gray text-sm mt-1">{t('kProfiles.modal.pleaseWait')}</p>
          </div>
        )}
        <form onSubmit={handleSubmit} className="p-4 space-y-4">
          {/* Profile Name — editable both on add and edit (BS-parity). Backend
              handles rename through the same set_kprofile path: H2D in-place
              via cali_idx, non-H2D via delete + re-add. */}
          <div>
            <label className="block text-sm text-bambu-gray mb-1">{t('kProfiles.modal.profileName')}</label>
            <input
              type="text"
              value={name}
              onChange={(e) => setName(e.target.value)}
              className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none"
              placeholder={t('kProfiles.modal.profileNamePlaceholder')}
              required
            />
          </div>

          {/* K-Value - always editable */}
          <div>
            <label className="block text-sm text-bambu-gray mb-1">{t('kProfiles.modal.kValue')}</label>
            <input
              type="text"
              inputMode="decimal"
              value={kValue}
              onChange={(e) => {
                // Allow typing any decimal value
                const val = e.target.value;
                if (val === '' || /^\d*\.?\d*$/.test(val)) {
                  setKValue(val);
                }
              }}
              onBlur={(e) => {
                // Round for display, never truncate the value being submitted.
                //
                // This used to do Math.trunc(num * 1000) / 1000, "like Bambu
                // Studio" — BS does no such thing. It formats for DISPLAY with
                // %.3f and stores what was parsed (CalibrationWizardSavePage /
                // CalibUtils::validate_input_k_value). Truncating the input
                // turned a real 0.0005 into 0.000, i.e. a saved profile with
                // pressure advance switched off, silently.
                const num = parseFloat(e.target.value);
                if (!isNaN(num)) {
                  setKValue(formatKForDisplay(num));
                }
              }}
              className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none font-mono"
              placeholder={t('kProfiles.modal.kValuePlaceholder')}
              required
            />
            <p className="text-xs text-bambu-gray mt-1">
              {t('kProfiles.modal.kValueHelp')}
            </p>
          </div>

          {/* Filament family — K-profiles bind to the family (filament_id),
              the same identity the printer's own table uses. Editing keeps
              the family fixed, as before. */}
          <div>
            <label className="block text-sm text-bambu-gray mb-1">{t('kProfiles.modal.filament')}</label>
            <FamilyPicker
              value={filamentId || null}
              disabled={!!profile}
              onChange={(id, family) => {
                setFilamentId(id || '');
                // Auto-generate profile name when a family is picked (new profiles
                // only; never overwrite user input).
                if (!profile && id && !name && family) {
                  const flowLabel = nozzleType === 'HH00' ? 'HF' : 'S';
                  setName(`${flowLabel} ${family.alias}`);
                }
              }}
            />
          </div>

          {/* Flow Type and Nozzle Size - read-only when editing.
              Flow Type is dropped entirely on models that ship a single
              nozzle variant (#1748) — BS hides it there too, and the firmware
              discards whatever is chosen. The grid collapses to one column so
              Nozzle Size does not sit next to a gap. */}
          <div className={supportsFlowType ? 'grid grid-cols-2 gap-4' : ''}>
            {supportsFlowType && (
            <div>
              <label className="block text-sm text-bambu-gray mb-1">{t('kProfiles.modal.flowType')}</label>
              <Select
                className={`w-full ${profile ? 'opacity-60 cursor-not-allowed' : ''}`}
                value={nozzleType}
                onChange={(e) => {
                  const newNozzleType = e.target.value;
                  setNozzleType(newNozzleType);
                  // Update profile name when flow type changes (for new profiles)
                  // Only auto-generate if name is empty - don't overwrite user input.
                  // HH00 = High Flow (HF), HS00 = Standard (S) — matches the
                  // option list below; previously this ternary was inverted.
                  if (!profile && filamentId && !name) {
                    const selectedFilament = knownFilaments.find(f => f.id === filamentId);
                    if (selectedFilament) {
                      const flowLabel = newNozzleType === 'HH00' ? 'HF' : 'S';
                      setName(`${flowLabel} ${selectedFilament.name}`);
                    }
                  }
                }}
                disabled={!!profile}
              >
                <option value="HH00">{t('kProfiles.modal.highFlow')}</option>
                <option value="HS00">{t('kProfiles.modal.standard')}</option>
              </Select>
            </div>
            )}
            <div>
              <label className="block text-sm text-bambu-gray mb-1">{t('kProfiles.modal.nozzleSize')}</label>
              <Select
                className={`w-full ${profile ? 'opacity-60 cursor-not-allowed' : ''}`}
                value={modalDiameter}
                onChange={(e) => setModalDiameter(e.target.value)}
                disabled={!!profile}
              >
                <option value="0.2">0.2mm</option>
                <option value="0.4">0.4mm</option>
                <option value="0.6">0.6mm</option>
                <option value="0.8">0.8mm</option>
              </Select>
            </div>
          </div>

          {/* Extruder - only show for dual-nozzle printers */}
          {isDualNozzle && (
            <div>
              <label className="block text-sm text-bambu-gray mb-1">
                {profile ? t('kProfiles.modal.extruder') : t('kProfiles.modal.extruders')}
              </label>
              {profile ? (
                // Read-only display for editing
                <div className="px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white opacity-60">
                  {profile.extruder_id === 1 ? t('kProfiles.modal.left') : t('kProfiles.modal.right')}
                </div>
              ) : (
                // Checkboxes for new profile - can select both
                <div className="flex gap-4">
                  <label className="flex items-center gap-2 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={selectedExtruders.includes(1)}
                      onChange={(e) => {
                        if (e.target.checked) {
                          setSelectedExtruders([...selectedExtruders, 1]);
                        } else {
                          setSelectedExtruders(selectedExtruders.filter(id => id !== 1));
                        }
                      }}
                      className="w-4 h-4 rounded border-bambu-dark-tertiary bg-bambu-dark text-bambu-green focus:ring-bambu-green focus:ring-offset-0 accent-bambu-green"
                    />
                    <span className="text-white">{t('kProfiles.modal.left')}</span>
                  </label>
                  <label className="flex items-center gap-2 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={selectedExtruders.includes(0)}
                      onChange={(e) => {
                        if (e.target.checked) {
                          setSelectedExtruders([...selectedExtruders, 0]);
                        } else {
                          setSelectedExtruders(selectedExtruders.filter(id => id !== 0));
                        }
                      }}
                      className="w-4 h-4 rounded border-bambu-dark-tertiary bg-bambu-dark text-bambu-green focus:ring-bambu-green focus:ring-offset-0 accent-bambu-green"
                    />
                    <span className="text-white">{t('kProfiles.modal.right')}</span>
                  </label>
                </div>
              )}
            </div>
          )}

          {/* Notes */}
          <div>
            <label className="block text-sm text-bambu-gray mb-1">{t('kProfiles.modal.notes')}</label>
            <textarea
              value={note}
              onChange={(e) => setNote(e.target.value)}
              placeholder={t('kProfiles.modal.notesPlaceholder')}
              rows={2}
              className="w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white placeholder-bambu-gray focus:border-bambu-green focus:outline-none resize-none"
            />
            <p className="text-xs text-bambu-gray mt-1">
              {t('kProfiles.modal.notesHelp')}
            </p>
          </div>

          <div className="flex gap-2 pt-4">
            {profile && (
              <Button
                type="button"
                variant="secondary"
                onClick={() => setShowDeleteConfirm(true)}
                disabled={deleteMutation.isPending || isSyncing || !hasPermission('kprofiles:delete')}
                aria-label={!hasPermission('kprofiles:delete') ? t('kProfiles.permission.noDelete') : undefined} data-hint={!hasPermission('kprofiles:delete') ? t('kProfiles.permission.noDelete') : undefined}
                className="text-red-500 hover:bg-red-500/10"
              >
                {deleteMutation.isPending ? (
                  <Loader2 className="w-4 h-4 animate-spin" />
                ) : (
                  <Trash2 className="w-4 h-4" />
                )}
              </Button>
            )}
            <Button
              type="button"
              variant="secondary"
              onClick={onClose}
              disabled={isSyncing}
              className="flex-1"
            >
              {t('common.cancel')}
            </Button>
            <Button
              type="submit"
              disabled={saveMutation.isPending || isSyncing || !hasPermission(profile ? 'kprofiles:update' : 'kprofiles:create')}
              data-hint={!hasPermission(profile ? 'kprofiles:update' : 'kprofiles:create') ? t(profile ? 'kProfiles.permission.noUpdate' : 'kProfiles.permission.noCreate') : undefined}
              className="flex-1"
            >
              {saveMutation.isPending ? (
                <Loader2 className="w-4 h-4 animate-spin" />
              ) : (
                <Gauge className="w-4 h-4" />
              )}
              {t('common.save')}
            </Button>
          </div>
        </form>
      </Modal>

      {/* Delete Confirmation Modal */}
      {showDeleteConfirm && (
        <Modal
          onClose={() => setShowDeleteConfirm(false)}
          hideClose
          ariaLabel={t('kProfiles.deleteConfirm.title')}
          size="sm"
        >
          <div className="p-4">
            <div className="flex items-center gap-3 mb-4">
              <div className="w-10 h-10 rounded-full bg-red-100 dark:bg-red-500/20 flex items-center justify-center">
                <Trash2 className="w-5 h-5 text-red-500" />
              </div>
              <div>
                <h3 className="text-lg font-semibold text-white">{t('kProfiles.deleteConfirm.title')}</h3>
                <p className="text-sm text-bambu-gray">{t('kProfiles.deleteConfirm.cannotUndo')}</p>
              </div>
            </div>
            <p className="text-bambu-gray mb-4">
              {t('kProfiles.deleteConfirm.message', { name: profile?.name })}
            </p>
            <div className="flex gap-3">
              <Button
                variant="secondary"
                onClick={() => setShowDeleteConfirm(false)}
                className="flex-1"
              >
                {t('common.cancel')}
              </Button>
              <Button
                onClick={() => {
                  setShowDeleteConfirm(false);
                  handleDelete();
                }}
                disabled={deleteMutation.isPending}
                className="flex-1 bg-red-500 hover:bg-red-600 text-white"
              >
                {deleteMutation.isPending ? (
                  <Loader2 className="w-4 h-4 animate-spin" />
                ) : (
                  <Trash2 className="w-4 h-4" />
                )}
                {t('common.delete')}
              </Button>
            </div>
          </div>
        </Modal>
      )}
    </>
  );
}

type ExtruderFilter = 'all' | 'left' | 'right';
type FlowTypeFilter = 'all' | 'hf' | 's';
type SortOption = 'name' | 'k_value' | 'filament';

// localStorage keys
const STORAGE_KEYS = {
  NOZZLE_DIAMETER: 'bambusy_kprofiles_nozzle',
  SORT_OPTION: 'bambusy_kprofiles_sort',
};

export function KProfilesView() {
  const { t } = useTranslation();
  const { showToast } = useToast();
  const { hasPermission } = useAuth();
  const [selectedPrinter, setSelectedPrinter] = useState<number | null>(null);
  // Load nozzle diameter from localStorage
  const [nozzleDiameter, setNozzleDiameter] = useState(() => {
    const saved = localStorage.getItem(STORAGE_KEYS.NOZZLE_DIAMETER);
    return saved || '0.4';
  });
  const [editingProfile, setEditingProfile] = useState<KProfile | null>(null);
  const [showAddModal, setShowAddModal] = useState(false);
  const [copyingProfile, setCopyingProfile] = useState<KProfile | null>(null);
  const [searchQuery, setSearchQuery] = useState('');
  const [extruderFilter, setExtruderFilter] = useState<ExtruderFilter>('all');
  // A direct rack: the PrintTool tabs of Studio's history (`CaliHistoryDialog`) — 'all' or a PrintTool number.
  const [printToolFilter, setPrintToolFilter] = useState<'all' | number>('all');
  const [flowTypeFilter, setFlowTypeFilter] = useState<FlowTypeFilter>('all');
  // Load sort option from localStorage
  const [sortOption, setSortOption] = useState<SortOption>(() => {
    const saved = localStorage.getItem(STORAGE_KEYS.SORT_OPTION);
    return (saved as SortOption) || 'name';
  });
  // Bulk selection mode
  // Use composite key: `${slot_id}_${extruder_id}` since slot_id alone is not unique across extruders
  const [selectionMode, setSelectionMode] = useState(false);
  const [selectedProfiles, setSelectedProfiles] = useState<Set<string>>(new Set());
  const [showBulkDeleteConfirm, setShowBulkDeleteConfirm] = useState(false);
  const [bulkDeleteInProgress, setBulkDeleteInProgress] = useState(false);

  // Helper to create unique profile key for selection - wrapped in useCallback to prevent re-renders
  const getProfileKey = useCallback((profile: KProfile) => `${profile.slot_id}_${profile.extruder_id}`, []);

  // Save nozzle diameter to localStorage when it changes
  useEffect(() => {
    localStorage.setItem(STORAGE_KEYS.NOZZLE_DIAMETER, nozzleDiameter);
  }, [nozzleDiameter]);

  // Save sort option to localStorage when it changes
  useEffect(() => {
    localStorage.setItem(STORAGE_KEYS.SORT_OPTION, sortOption);
  }, [sortOption]);

  // Get available printers
  const { data: printers, isLoading: printersLoading } = useQuery({
    queryKey: ['printers'],
    queryFn: api.getPrinters,
  });

  // Get K-profiles for selected printer (filtered by nozzle diameter)
  const {
    data: kprofiles,
    isLoading: kprofilesLoading,
    isFetching,
    error: kprofilesError,
    refetch: refetchProfiles,
  } = useQuery({
    queryKey: ['kprofiles', selectedPrinter, nozzleDiameter],
    queryFn: async () => {
      console.log('[KProfiles] Fetching profiles for printer', selectedPrinter, 'nozzle', nozzleDiameter);
      const result = await api.getKProfiles(selectedPrinter!, nozzleDiameter);
      console.log('[KProfiles] Received profiles:', result?.profiles?.length || 0, 'profiles');
      return result;
    },
    enabled: !!selectedPrinter,
    retry: false,
    staleTime: 0,  // Always consider data stale to ensure fresh fetch
    gcTime: 0,  // Don't cache results
    refetchOnMount: 'always',  // Always refetch when component mounts
  });

  // Also fetch 0.4mm profiles for the filament dropdown (most filaments are calibrated for 0.4mm)
  const { data: allProfiles } = useQuery({
    queryKey: ['kprofiles', selectedPrinter, '0.4'],
    queryFn: () => api.getKProfiles(selectedPrinter!, '0.4'),
    enabled: !!selectedPrinter,
    // As the list above: a table the printer did not answer for (504) is not
    // asked for three more times behind the operator's back.
    retry: false,
    staleTime: 60000,  // Cache for 1 minute
  });

  // The dropdown asks "which filament is this profile for", which is a question
  // about the filament, not about a nozzle — so it takes the UNION of the 0.4mm
  // list above and whatever the selected diameter returned. It used to read
  // `allProfiles?.profiles || kprofiles?.profiles`, and an empty array is truthy
  // in JS: on a printer with no 0.4mm profiles at all the intended fallback never
  // fired and the dropdown was simply empty. Deduped by filament_id downstream.
  const filamentSourceProfiles = React.useMemo(
    () => [...(allProfiles?.profiles ?? []), ...(kprofiles?.profiles ?? [])],
    [allProfiles?.profiles, kprofiles?.profiles],
  );

  // Fetch builtin filament names for accurate filament_id → name resolution
  const { data: builtinFilaments } = useQuery({
    queryKey: ['builtinFilaments'],
    queryFn: () => api.getBuiltinFilaments(),
    staleTime: 300000,  // Cache for 5 minutes (static data)
  });

  // Fetch filament_id → name mapping for user cloud presets (P* IDs)
  const { data: filamentIdMap } = useQuery({
    queryKey: ['filamentIdMap'],
    queryFn: () => api.getFilamentIdMap(),
    staleTime: 300000,  // Cache for 5 minutes
  });

  // Fetch K-profile notes (stored locally)
  const {
    data: notesData,
    refetch: refetchNotes,
  } = useQuery({
    queryKey: ['kprofile-notes', selectedPrinter],
    queryFn: () => api.getKProfileNotes(selectedPrinter!),
    enabled: !!selectedPrinter,
    staleTime: 30000,  // Cache for 30 seconds
  });

  // Check if error is due to printer not being connected
  const isOfflineError = kprofilesError?.message?.includes('not connected');
  // The printer was asked and did not answer: its table is unknown, NOT empty
  // (upstream 080d866fb). Without this the page offered "create the first
  // profile" over profiles that exist. Told by the refusal's code.
  const isUnreadError = kprofilesError instanceof ApiError && kprofilesError.code === 'kprofiles_unread';

  // Auto-select first connected printer
  useEffect(() => {
    if (!selectedPrinter && printers && printers.length > 0) {
      const activePrinter = printers.find((p) => p.is_active);
      if (activePrinter) {
        setSelectedPrinter(activePrinter.id);
      }
    }
  }, [selectedPrinter, printers]);

  // Refetch profiles when printer selection changes
  useEffect(() => {
    if (selectedPrinter) {
      // Delay refetch to ensure query is enabled after state update
      const timer = setTimeout(() => {
        refetchProfiles();
      }, 150);
      return () => clearTimeout(timer);
    }
  }, [selectedPrinter, nozzleDiameter]); // eslint-disable-line react-hooks/exhaustive-deps

  // Get connected printers for display
  const connectedPrinters = printers?.filter((p) => p.is_active) || [];

  // Build filament lookup for name resolution (builtin + user cloud presets)
  const builtinFilamentMap = React.useMemo(() => {
    const map = new Map<string, string>();
    if (builtinFilaments) {
      for (const bf of builtinFilaments) {
        map.set(bf.filament_id, bf.name);
      }
    }
    // Also add user cloud presets (P* filament_ids resolved from cloud details)
    if (filamentIdMap) {
      for (const [fid, name] of Object.entries(filamentIdMap)) {
        if (!map.has(fid)) {
          map.set(fid, name);
        }
      }
    }
    return map;
  }, [builtinFilaments, filamentIdMap]);

  // Enriched builtin filaments array (builtin + cloud presets merged)
  // Pass this to modals so they have the full filament name lookup
  const enrichedBuiltinFilaments = React.useMemo(() => {
    return Array.from(builtinFilamentMap.entries()).map(([fid, name]) => ({
      filament_id: fid,
      name,
    }));
  }, [builtinFilamentMap]);

  // Resolve filament name: builtin table first, then extract from profile name
  const resolveFilamentName = React.useCallback((profile: KProfile) => {
    return builtinFilamentMap.get(profile.filament_id) || extractFilamentName(profile.name);
  }, [builtinFilamentMap]);

  // Filter and sort profiles
  // Note: nozzle diameter filtering is done server-side via MQTT request
  const filteredProfiles = React.useMemo(() => {
    if (!kprofiles?.profiles) return [];

    const filtered = kprofiles.profiles.filter((p) => {
      // Search filter - match name or filament_id (case-insensitive)
      const query = searchQuery.toLowerCase();
      const matchesSearch =
        !query ||
        p.name.toLowerCase().includes(query) ||
        p.filament_id.toLowerCase().includes(query);

      // Extruder filter
      const matchesExtruder =
        extruderFilter === 'all' ||
        (extruderFilter === 'left' && p.extruder_id === 1) ||
        (extruderFilter === 'right' && p.extruder_id === 0);

      // Flow type filter (HH = High Flow, HS = Standard). Profiles the printer
      // reported no flow type for match neither — which is why the control is
      // hidden altogether when that is all of them (#1748).
      const matchesFlowType =
        flowTypeFilter === 'all' ||
        (flowTypeFilter === 'hf' && p.nozzle_id.startsWith('HH')) ||
        (flowTypeFilter === 's' && p.nozzle_id.startsWith('HS'));

      const matchesPrintTool = printToolFilter === 'all' || rackPrintTool(p) === printToolFilter;

      return matchesSearch && matchesExtruder && matchesFlowType && matchesPrintTool;
    });

    // Sort profiles
    return filtered.sort((a, b) => {
      switch (sortOption) {
        case 'k_value':
          return parseFloat(a.k_value) - parseFloat(b.k_value);
        case 'filament':
          return resolveFilamentName(a).localeCompare(resolveFilamentName(b));
        case 'name':
        default:
          return a.name.localeCompare(b.name);
      }
    });
  }, [kprofiles?.profiles, searchQuery, extruderFilter, flowTypeFilter, printToolFilter, sortOption, resolveFilamentName]);


  // Does this model offer a Standard / High Flow choice? BS's own gate for this
  // dialog, answered server-side from the mirrored per-model config plus the
  // live MQTT flags (#1748). Comes off the K-profiles response rather than the
  // printer list because half of it is live state — see
  // printer_configs.supports_nozzle_flow_type.
  const supportsFlowType = kprofiles?.supports_flow_type ?? false;
  // A direct rack (H3C / P3C): Studio's PrintTool tabs, and its "Nozzle ID" cell under "All" only.
  const printToolCount = kprofiles?.print_tool_count ?? 0;
  const showNozzleId = printToolCount > 0 && printToolFilter === 'all';

  // Hiding the filter must not leave its value applied. Set "HF only" on a
  // printer that offers flow types, switch to one that does not, and the list
  // would come back empty with nothing on screen to undo it — the same dead end
  // the library's server-side tag filter produced.
  useEffect(() => {
    if (!supportsFlowType) setFlowTypeFilter('all');
  }, [supportsFlowType]);

  // Check if selected printer is dual-nozzle (auto-detected from MQTT temperature data)
  const selectedPrinterData = printers?.find((p) => p.id === selectedPrinter);
  const isDualNozzle = selectedPrinterData?.nozzle_count === 2;

  // Keyboard shortcuts
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      // Don't trigger shortcuts when typing in input fields
      if (e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement || e.target instanceof HTMLSelectElement) {
        return;
      }
      // Don't trigger when modal is open
      if (editingProfile || showAddModal || copyingProfile) {
        return;
      }
      // Page shortcuts stay quiet under a modal — the stack owns Esc there.
      if (isAnyModalOpen()) {
        return;
      }

      if (e.key === 'r' || e.key === 'R') {
        e.preventDefault();
        refetchProfiles();
      } else if (e.key === 'n' || e.key === 'N') {
        e.preventDefault();
        setShowAddModal(true);
      } else if (e.key === 'Escape' && selectionMode) {
        e.preventDefault();
        setSelectionMode(false);
        setSelectedProfiles(new Set());
      }
    };

    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [editingProfile, showAddModal, copyingProfile, selectionMode, refetchProfiles]);

  // Export profiles to JSON file
  const handleExport = useCallback(() => {
    if (!kprofiles?.profiles || kprofiles.profiles.length === 0) {
      showToast(t('kProfiles.toast.noProfilesToExport'), 'error');
      return;
    }

    const exportData = {
      version: 1,
      exported_at: new Date().toISOString(),
      printer: selectedPrinterData?.name || 'Unknown',
      nozzle_diameter: nozzleDiameter,
      profiles: kprofiles.profiles.map(p => ({
        name: p.name,
        k_value: p.k_value,
        // An automatic result's N travels with it (files without it import N 0, as before).
        n_coef: p.n_coef,
        filament_id: p.filament_id,
        nozzle_id: p.nozzle_id,
        nozzle_diameter: p.nozzle_diameter,
        extruder_id: p.extruder_id,
      })),
    };

    const blob = new Blob([JSON.stringify(exportData, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `kprofiles_${selectedPrinterData?.name || 'printer'}_${nozzleDiameter}mm_${new Date().toISOString().split('T')[0]}.json`;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
    showToast(t('kProfiles.toast.exportedProfiles', { count: kprofiles.profiles.length }));
  }, [kprofiles?.profiles, selectedPrinterData, nozzleDiameter, showToast, t]);

  // Import profiles from JSON file
  const handleImport = useCallback(() => {
    const input = document.createElement('input');
    input.type = 'file';
    input.accept = '.json';
    input.onchange = async (e) => {
      const file = (e.target as HTMLInputElement).files?.[0];
      if (!file) return;

      try {
        const text = await file.text();
        const data = JSON.parse(text);

        if (!data.profiles || !Array.isArray(data.profiles)) {
          showToast(t('kProfiles.toast.invalidFileFormat'), 'error');
          return;
        }

        // Import profiles one by one
        let imported = 0;
        let importUnconfirmed = 0;
        for (const p of data.profiles) {
          if (!p.name || !p.k_value || !p.filament_id) continue;

          try {
            const importResult = await api.setKProfile(selectedPrinter!, {
              name: p.name,
              k_value: parseFloat(p.k_value).toFixed(6),
              filament_id: p.filament_id,
              // Standard, not High Flow (#1748). The old fallback stamped
              // `HH00-…` onto every profile in a file that carried no nozzle
              // identity — a guess, and the *less* common of the two. Missing
              // means Standard everywhere else in this file and in BS.
              nozzle_id: p.nozzle_id || `HS00-${nozzleDiameter}`,
              nozzle_diameter: p.nozzle_diameter || nozzleDiameter,
              extruder_id: p.extruder_id ?? 0,
              slot_id: 0, // Always create new
              ...(typeof p.n_coef === 'string' && p.n_coef ? { n_coef: p.n_coef } : {}),
            });
            imported++;
            if (importResult?.confirmed === false) importUnconfirmed++;
            // Small delay between imports
            await new Promise(resolve => setTimeout(resolve, 500));
          } catch (err) {
            console.error('Failed to import profile:', p.name, err);
          }
        }

        if (importUnconfirmed > 0) {
          showToast(t('kProfiles.toast.importedProfilesUnconfirmed', { count: imported, total: data.profiles.length, unconfirmed: importUnconfirmed }), 'warning');
        } else {
          showToast(t('kProfiles.toast.importedProfiles', { count: imported, total: data.profiles.length }));
        }
        refetchProfiles();
      } catch (err) {
        console.error('Import error:', err);
        showToast(t('kProfiles.toast.failedToParseImport'), 'error');
      }
    };
    input.click();
  }, [selectedPrinter, nozzleDiameter, showToast, refetchProfiles, t]);

  // Toggle profile selection using composite key
  const toggleProfileSelection = useCallback((profileKey: string) => {
    setSelectedProfiles(prev => {
      const next = new Set(prev);
      if (next.has(profileKey)) {
        next.delete(profileKey);
      } else {
        next.add(profileKey);
      }
      return next;
    });
  }, []);

  // Select all visible profiles
  const selectAllProfiles = useCallback(() => {
    setSelectedProfiles(new Set(filteredProfiles.map(p => getProfileKey(p))));
  }, [filteredProfiles, getProfileKey]);

  // Delete selected profiles
  const handleBulkDelete = useCallback(() => {
    if (selectedProfiles.size === 0) return;
    setShowBulkDeleteConfirm(true);
  }, [selectedProfiles.size]);

  // Execute the actual bulk delete
  const executeBulkDelete = useCallback(async () => {
    const profilesToDelete = filteredProfiles.filter(p => selectedProfiles.has(getProfileKey(p)));
    setBulkDeleteInProgress(true);

    let deleted = 0;
    let deleteUnconfirmed = 0;
    for (const profile of profilesToDelete) {
      try {
        const deleteResult = await api.deleteKProfile(selectedPrinter!, {
          slot_id: profile.slot_id,
          extruder_id: profile.extruder_id,
          nozzle_id: profile.nozzle_id,
          nozzle_diameter: profile.nozzle_diameter,
          filament_id: profile.filament_id,
          setting_id: profile.setting_id,
          ...rackHotendOf(profile),
        });
        deleted++;
        if (deleteResult?.confirmed === false) deleteUnconfirmed++;
        // Small delay between deletes
        await new Promise(resolve => setTimeout(resolve, 300));
      } catch (err) {
        console.error('Failed to delete profile:', profile.name, err);
      }
    }

    if (deleteUnconfirmed > 0) {
      showToast(t('kProfiles.toast.profilesDeletedUnconfirmed', { count: deleted, unconfirmed: deleteUnconfirmed }), 'warning');
    } else {
      showToast(t('kProfiles.toast.profilesDeleted', { count: deleted }));
    }
    setBulkDeleteInProgress(false);
    setShowBulkDeleteConfirm(false);
    setSelectionMode(false);
    setSelectedProfiles(new Set());
    refetchProfiles();
  }, [selectedPrinter, selectedProfiles, filteredProfiles, showToast, refetchProfiles, getProfileKey, t]);

  // Resolve a profile to its stable filament_calibration.id via the map
  // returned by the listing endpoint. Notes are keyed by fc_id since m065.
  const getFcId = useCallback((profile: KProfile): number | null => {
    const map = kprofiles?.fc_id_by_cali_idx;
    if (!map) return null;
    return map[profile.slot_id] ?? null;
  }, [kprofiles]);

  // Save note for a profile. Sends fc_id when known, falls back to setting_id
  // hint so the backend can resolve via the printer's live K-profile list.
  const handleSaveNote = useCallback(async (
    profile: KProfile | null,
    profileSettingIdHint: string | undefined,
    noteText: string,
  ) => {
    if (!selectedPrinter) return;
    try {
      const fcId = profile ? getFcId(profile) : null;
      await api.setKProfileNote(selectedPrinter, {
        filament_calibration_id: fcId ?? undefined,
        setting_id: profileSettingIdHint,
        note: noteText,
      });
      refetchNotes();
    } catch (err) {
      console.error('Failed to save note:', err);
      showToast(t('kProfiles.toast.failedToSaveNote'), 'error');
    }
  }, [selectedPrinter, getFcId, refetchNotes, showToast, t]);

  // Get note for a profile (looks up by stable filament_calibration_id).
  const getNoteWithKey = useCallback((profile: KProfile): { note: string; key: number | null } => {
    if (!notesData?.notes) return { note: '', key: null };
    const fcId = getFcId(profile);
    if (fcId == null) return { note: '', key: null };
    const note = notesData.notes[fcId];
    return note ? { note, key: fcId } : { note: '', key: null };
  }, [notesData, getFcId]);

  // Simple getter for display purposes
  const getNote = useCallback((profile: KProfile) => {
    return getNoteWithKey(profile).note;
  }, [getNoteWithKey]);

  if (printersLoading) {
    return (
      <div className="flex justify-center py-12">
        <Loader2 className="w-8 h-8 text-bambu-green animate-spin" />
      </div>
    );
  }

  if (!printers || printers.length === 0) {
    return (
      <Card>
        <CardContent className="py-12 text-center">
          <AlertCircle className="w-12 h-12 text-bambu-gray mx-auto mb-4" />
          <h3 className="text-lg font-semibold text-white mb-2">{t('kProfiles.noPrintersConfigured')}</h3>
          <p className="text-bambu-gray">
            {t('kProfiles.addPrinterInSettings')}
          </p>
        </CardContent>
      </Card>
    );
  }

  if (connectedPrinters.length === 0) {
    return (
      <Card>
        <CardContent className="py-12 text-center">
          <Printer className="w-12 h-12 text-bambu-gray mx-auto mb-4" />
          <h3 className="text-lg font-semibold text-white mb-2">{t('kProfiles.noActivePrinters')}</h3>
          <p className="text-bambu-gray">
            {t('kProfiles.enablePrinterConnection')}
          </p>
        </CardContent>
      </Card>
    );
  }

  return (
    <>
      {/* Loading overlay when refetching profiles (not initial load) */}
      {isFetching && !kprofilesLoading && (
        // not-a-modal: loading
        <div className="fixed inset-0 bg-black/50 backdrop-blur-sm flex flex-col items-center justify-center z-40">
          <Loader2 className="w-10 h-10 text-bambu-green animate-spin mb-3" />
          <p className="text-white font-medium">{t('kProfiles.loadingProfiles')}</p>
        </div>
      )}

      {/* Printer & Nozzle Selector */}
      <div className="flex flex-wrap gap-4 mb-4">
        <div className="flex-1 min-w-48">
          <label className="block text-sm text-bambu-gray mb-1">{t('kProfiles.printer')}</label>
          <Select
            className="w-full"
            value={selectedPrinter || ''}
            onChange={(e) => setSelectedPrinter(parseInt(e.target.value))}
          >
            {connectedPrinters.map((printer) => (
              <option key={printer.id} value={printer.id}>
                {printer.name}
              </option>
            ))}
          </Select>
        </div>

        <div className="w-32">
          <label className="block text-sm text-bambu-gray mb-1">{t('kProfiles.nozzle')}</label>
          <Select
            className="w-full"
            value={nozzleDiameter}
            onChange={(e) => setNozzleDiameter(e.target.value)}
          >
            <option value="0.2">0.2mm</option>
            <option value="0.4">0.4mm</option>
            <option value="0.6">0.6mm</option>
            <option value="0.8">0.8mm</option>
          </Select>
        </div>

        <div className="flex items-end gap-2">
          <Button
            variant="secondary"
            onClick={() => refetchProfiles()}
            disabled={isFetching || !hasPermission('kprofiles:read')}
            data-hint={!hasPermission('kprofiles:read') ? t('kProfiles.permission.noRead') : undefined}
          >
            <RefreshCw className={`w-4 h-4 ${isFetching ? 'animate-spin' : ''}`} />
            {t('kProfiles.refresh')}
          </Button>
          <Button
            onClick={() => setShowAddModal(true)}
            disabled={!hasPermission('kprofiles:create')}
            data-hint={!hasPermission('kprofiles:create') ? t('kProfiles.permission.noCreate') : undefined}
          >
            <Plus className="w-4 h-4" />
            {t('kProfiles.addProfile')}
          </Button>
        </div>
      </div>

      {/* Search & Filter Row */}
      <div className="flex flex-wrap gap-4 mb-4">
        <div className="flex-1 min-w-48 relative">
          <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-bambu-gray" />
          <input
            type="text"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder={t('kProfiles.searchPlaceholder')}
            className="w-full pl-10 pr-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white placeholder-bambu-gray focus:border-bambu-green focus:outline-none"
          />
        </div>
        {isDualNozzle && (
          <div className="w-36">
            <Select aria-label={t('common.filterHint.extruder')} data-hint={t('common.filterHint.extruder')}
              className="w-full"
              value={extruderFilter}
              onChange={(e) => setExtruderFilter(e.target.value as ExtruderFilter)}
            >
              <option value="all">{t('kProfiles.allExtruders')}</option>
              <option value="left">{t('kProfiles.leftOnly')}</option>
              <option value="right">{t('kProfiles.rightOnly')}</option>
            </Select>
          </div>
        )}
        {printToolCount > 0 && (
          <div className="w-36">
            <Select
              className="w-full"
              value={String(printToolFilter)}
              onChange={(e) => setPrintToolFilter(e.target.value === 'all' ? 'all' : Number(e.target.value))}
              aria-label={t('kProfiles.printToolHint')}
              data-hint={t('kProfiles.printToolHint')}
              data-testid="kprofile-print-tool-filter"
            >
              <option value="all">{t('kProfiles.allPrintTools')}</option>
              {Array.from({ length: printToolCount }, (_, i) => i + 1).map((n) => (
                <option key={n} value={n}>{`PrintTool ${n}`}</option>
              ))}
            </Select>
          </div>
        )}
        {/* Hidden, not disabled, on a model with a single nozzle variant
            (#1748): every setting other than "All" can only ever empty the list,
            so the control has nothing to offer. */}
        {supportsFlowType && (
          <div className="w-32">
            <Select aria-label={t('common.filterHint.flow')} data-hint={t('common.filterHint.flow')}
              className="w-full"
              value={flowTypeFilter}
              onChange={(e) => setFlowTypeFilter(e.target.value as FlowTypeFilter)}
            >
              <option value="all">{t('kProfiles.allFlow')}</option>
              <option value="hf">{t('kProfiles.hfOnly')}</option>
              <option value="s">{t('kProfiles.sOnly')}</option>
            </Select>
          </div>
        )}
        <div className="w-32">
          <Select aria-label={t('common.filterHint.sortBy')} data-hint={t('common.filterHint.sortBy')}
            className="w-full"
            value={sortOption}
            onChange={(e) => setSortOption(e.target.value as SortOption)}
          >
            <option value="name">{t('kProfiles.sortName')}</option>
            <option value="k_value">{t('kProfiles.sortKValue')}</option>
            <option value="filament">{t('kProfiles.sortFilament')}</option>
          </Select>
        </div>
      </div>

      {/* Toolbar Row */}
      <div className="flex flex-wrap gap-2 mb-4">
        <Button
          variant="secondary"
          onClick={handleExport}
          disabled={!kprofiles?.profiles?.length || !hasPermission('kprofiles:read')}
          data-hint={!hasPermission('kprofiles:read') ? t('kProfiles.permission.noExport') : undefined}
        >
          <Download className="w-4 h-4" />
          {t('kProfiles.export')}
        </Button>
        <Button
          variant="secondary"
          onClick={handleImport}
          disabled={!hasPermission('kprofiles:create')}
          data-hint={!hasPermission('kprofiles:create') ? t('kProfiles.permission.noImport') : undefined}
        >
          <Upload className="w-4 h-4" />
          {t('kProfiles.import')}
        </Button>
        <div className="flex-1" />
        {selectionMode ? (
          <>
            <Button
              variant="secondary"
              onClick={selectAllProfiles}
            >
              <CheckSquare className="w-4 h-4" />
              {t('kProfiles.selectAll')}
            </Button>
            <Button
              variant="secondary"
              onClick={handleBulkDelete}
              disabled={selectedProfiles.size === 0 || !hasPermission('kprofiles:delete')}
              className="text-red-500 hover:bg-red-500/10"
              data-hint={!hasPermission('kprofiles:delete') ? t('kProfiles.permission.noDelete') : undefined}
            >
              <Trash2 className="w-4 h-4" />
              {t('kProfiles.delete')} ({selectedProfiles.size})
            </Button>
            <Button
              variant="secondary"
              onClick={() => {
                setSelectionMode(false);
                setSelectedProfiles(new Set());
              }}
            >
              <X className="w-4 h-4" />
              {t('common.cancel')}
            </Button>
          </>
        ) : (
          <Button
            variant="secondary"
            onClick={() => setSelectionMode(true)}
            disabled={!filteredProfiles.length || !hasPermission('kprofiles:delete')}
            data-hint={!hasPermission('kprofiles:delete') ? t('kProfiles.permission.noDelete') : undefined}
          >
            <CheckSquare className="w-4 h-4" />
            {t('kProfiles.select')}
          </Button>
        )}
      </div>

      {/* K-Profiles Grid */}
      {kprofilesLoading ? (
        <div className="flex justify-center py-12">
          <Loader2 className="w-8 h-8 text-bambu-green animate-spin" />
        </div>
      ) : isOfflineError ? (
        <Card>
          <CardContent className="py-12 text-center">
            <WifiOff className="w-12 h-12 text-bambu-gray mx-auto mb-4" />
            <h3 className="text-lg font-semibold text-white mb-2">{t('kProfiles.printerOffline')}</h3>
            <p className="text-bambu-gray mb-4">
              {t('kProfiles.printerOfflineDesc')}
            </p>
            <Button variant="secondary" onClick={() => refetchProfiles()}>
              <RefreshCw className="w-4 h-4" />
              {t('common.refresh')}
            </Button>
          </CardContent>
        </Card>
      ) : isUnreadError ? (
        <Card>
          <CardContent className="py-12 text-center">
            <AlertCircle className="w-12 h-12 text-amber-500 mx-auto mb-4" />
            <h3 className="text-lg font-semibold text-white mb-2">{t('kProfiles.readFailed')}</h3>
            <p className="text-bambu-gray mb-4">
              {t('kProfiles.readFailedDesc')}
            </p>
            <Button variant="secondary" onClick={() => refetchProfiles()}>
              <RefreshCw className="w-4 h-4" />
              {t('common.refresh')}
            </Button>
          </CardContent>
        </Card>
      ) : filteredProfiles.length > 0 ? (
        isDualNozzle ? (
          // Dual-nozzle: show Left/Right columns
          <div className="grid grid-cols-2 gap-4">
            {/* Left Extruder (extruder_id 1 on Bambu) */}
            <div>
              <h3 className="text-sm font-medium text-bambu-gray mb-2 px-1">{t('kProfiles.leftExtruder')}</h3>
              <div className="space-y-1">
                {filteredProfiles
                  .filter((p) => p.extruder_id === 1)
                  .map((profile) => (
                    <KProfileCard
                      supportsFlowType={supportsFlowType}
                      showNozzleId={showNozzleId}
                      key={getProfileKey(profile)}
                      profile={profile}
                      onEdit={() => setEditingProfile(profile)}
                      onCopy={() => setCopyingProfile(profile)}
                      selectionMode={selectionMode}
                      isSelected={selectedProfiles.has(getProfileKey(profile))}
                      onToggleSelect={() => toggleProfileSelection(getProfileKey(profile))}
                      note={getNote(profile)}
                    />
                  ))}
              </div>
            </div>
            {/* Right Extruder (extruder_id 0 on Bambu) */}
            <div>
              <h3 className="text-sm font-medium text-bambu-gray mb-2 px-1">{t('kProfiles.rightExtruder')}</h3>
              <div className="space-y-1">
                {filteredProfiles
                  .filter((p) => p.extruder_id === 0)
                  .map((profile) => (
                    <KProfileCard
                      supportsFlowType={supportsFlowType}
                      showNozzleId={showNozzleId}
                      key={getProfileKey(profile)}
                      profile={profile}
                      onEdit={() => setEditingProfile(profile)}
                      onCopy={() => setCopyingProfile(profile)}
                      selectionMode={selectionMode}
                      isSelected={selectedProfiles.has(getProfileKey(profile))}
                      onToggleSelect={() => toggleProfileSelection(getProfileKey(profile))}
                      note={getNote(profile)}
                    />
                  ))}
              </div>
            </div>
          </div>
        ) : (
          // Single-nozzle: show all profiles in one list
          <div className="space-y-1">
            {filteredProfiles.map((profile) => (
              <KProfileCard
                      supportsFlowType={supportsFlowType}
                showNozzleId={showNozzleId}
                key={getProfileKey(profile)}
                profile={profile}
                onEdit={() => setEditingProfile(profile)}
                onCopy={() => setCopyingProfile(profile)}
                selectionMode={selectionMode}
                isSelected={selectedProfiles.has(getProfileKey(profile))}
                onToggleSelect={() => toggleProfileSelection(getProfileKey(profile))}
                note={getNote(profile)}
              />
            ))}
          </div>
        )
      ) : searchQuery || extruderFilter !== 'all' || flowTypeFilter !== 'all' ? (
        <Card>
          <CardContent className="py-12 text-center">
            <Search className="w-12 h-12 text-bambu-gray mx-auto mb-4" />
            <h3 className="text-lg font-semibold text-white mb-2">{t('kProfiles.noMatchingProfiles')}</h3>
            <p className="text-bambu-gray">
              {t('kProfiles.noMatchingProfilesDesc')}
            </p>
          </CardContent>
        </Card>
      ) : (
        <Card>
          <CardContent className="py-12 text-center">
            <Gauge className="w-12 h-12 text-bambu-gray mx-auto mb-4" />
            <h3 className="text-lg font-semibold text-white mb-2">{t('kProfiles.noKProfiles')}</h3>
            <p className="text-bambu-gray mb-4">
              {t('kProfiles.noKProfilesDesc', { diameter: nozzleDiameter })}
            </p>
            <Button onClick={() => setShowAddModal(true)}>
              <Plus className="w-4 h-4" />
              {t('kProfiles.createFirstProfile')}
            </Button>
          </CardContent>
        </Card>
      )}

      {/* Edit Modal */}
      {editingProfile && selectedPrinter && (() => {
        const { note, key } = getNoteWithKey(editingProfile);
        return (
          <KProfileModal
            supportsFlowType={supportsFlowType}
            profile={editingProfile}
            printerId={selectedPrinter}
            nozzleDiameter={nozzleDiameter}
            existingProfiles={filamentSourceProfiles}
            builtinFilaments={enrichedBuiltinFilaments}
            isDualNozzle={isDualNozzle}
            initialNote={note}
            initialNoteKey={key}
            onSaveNote={handleSaveNote}
            hasPermission={hasPermission}
            onClose={() => {
              console.log('[KProfiles] Edit modal onClose - refetching profiles...');
              setEditingProfile(null);
              refetchProfiles();  // Refetch after close (handles delete case)
            }}
            onSave={() => {
              setEditingProfile(null);
              refetchProfiles();
            }}
          />
        );
      })()}

      {/* Add Modal */}
      {showAddModal && selectedPrinter && (
        <KProfileModal
            supportsFlowType={supportsFlowType}
          printerId={selectedPrinter}
          nozzleDiameter={nozzleDiameter}
          existingProfiles={filamentSourceProfiles}
          builtinFilaments={enrichedBuiltinFilaments}
          isDualNozzle={isDualNozzle}
          onSaveNote={handleSaveNote}
          hasPermission={hasPermission}
          onClose={() => {
            setShowAddModal(false);
            refetchProfiles();  // Refetch after close
          }}
          onSave={() => {
            setShowAddModal(false);
            refetchProfiles();
          }}
        />
      )}

      {/* Copy Modal - opens add modal with prefilled values from source profile */}
      {copyingProfile && selectedPrinter && (
        <KProfileModal
            supportsFlowType={supportsFlowType}
          printerId={selectedPrinter}
          nozzleDiameter={nozzleDiameter}
          existingProfiles={filamentSourceProfiles}
          builtinFilaments={enrichedBuiltinFilaments}
          isDualNozzle={isDualNozzle}
          onSaveNote={handleSaveNote}
          hasPermission={hasPermission}
          // Pass profile data but without slot_id to create a new profile
          profile={{
            ...copyingProfile,
            slot_id: 0,  // Force new profile creation
            name: `${copyingProfile.name} (Copy)`,  // Indicate it's a copy
          }}
          onClose={() => {
            setCopyingProfile(null);
            refetchProfiles();
          }}
          onSave={() => {
            setCopyingProfile(null);
            refetchProfiles();
          }}
        />
      )}

      {/* Bulk Delete Confirmation Modal */}
      {showBulkDeleteConfirm && (
        <Modal
          onClose={() => setShowBulkDeleteConfirm(false)}
          hideClose
          ariaLabel={t('kProfiles.bulkDelete.title')}
          size="sm"
        >
          <div className="p-4">
            <div className="flex items-center gap-3 mb-4">
              <div className="w-10 h-10 rounded-full bg-red-100 dark:bg-red-500/20 flex items-center justify-center">
                <Trash2 className="w-5 h-5 text-red-500" />
              </div>
              <div>
                <h3 className="text-lg font-semibold text-white">{t('kProfiles.bulkDelete.title')}</h3>
                <p className="text-sm text-bambu-gray">{t('kProfiles.bulkDelete.cannotUndo')}</p>
              </div>
            </div>
            <p className="text-bambu-gray mb-4">
              {t('kProfiles.bulkDelete.message', { count: selectedProfiles.size })}
            </p>
            <div className="flex gap-3">
              <Button
                variant="secondary"
                onClick={() => setShowBulkDeleteConfirm(false)}
                disabled={bulkDeleteInProgress}
                className="flex-1"
              >
                {t('common.cancel')}
              </Button>
              <Button
                onClick={executeBulkDelete}
                disabled={bulkDeleteInProgress}
                className="flex-1 bg-red-500 hover:bg-red-600 text-white"
              >
                {bulkDeleteInProgress ? (
                  <Loader2 className="w-4 h-4 animate-spin" />
                ) : (
                  <Trash2 className="w-4 h-4" />
                )}
                {t('common.delete')}
              </Button>
            </div>
          </div>
        </Modal>
      )}
    </>
  );
}
