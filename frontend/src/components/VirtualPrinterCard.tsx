import { useState, useEffect } from 'react';
import { useTranslation } from 'react-i18next';
import { useMutation, useQueries, useQueryClient, useQuery } from '@tanstack/react-query';
import {
  Loader2, Check, AlertTriangle, Eye, EyeOff, Info,
  ChevronDown, ChevronRight, ArrowRightLeft, Trash2, X, Copy, Stethoscope,
} from 'lucide-react';
import { api, multiVirtualPrinterApi } from '../api/client';
import type { VirtualPrinterConfig } from '../api/client';
import { Card, CardContent } from './Card';
import { Button } from './Button';
import { ConfirmModal } from './ConfirmModal';
import { VirtualPrinterDiagnosticModal } from './VirtualPrinterDiagnosticModal';
import { useToast } from '../contexts/ToastContext';
import { FolderTreeSelect } from './FolderTreeSelect';
import { Select } from './Select';
import { modelCompatibility } from '../utils/modelCompatibility';
import { VirtualPrinterNozzleFields } from './VirtualPrinterNozzleFields';
import { isDualNozzleModel } from '../utils/printerCapabilities';
import { NO_AUTOFILL_SECRET } from '../utils/noAutofill';

type LocalMode = 'print_queue' | 'auto_queue' | 'file_manager' | 'proxy';
type DisplayMode = 'print_queue' | 'file_manager' | 'proxy';

// Backend keeps print_queue / auto_queue as separate mode strings, but the UI
// folds them into a single "Queue" radio + an "Auto-select printer" toggle.
const MODE_LABELS: Record<DisplayMode, string> = {
  print_queue: 'queue',
  file_manager: 'fileManager',
  proxy: 'proxy',
};

const DISPLAY_MODES: readonly DisplayMode[] = ['print_queue', 'file_manager', 'proxy'] as const;

// Depth-first flatten of the library folder tree for a single <select>.
// Each row carries depth for indented labels — same pattern used by
// MakerworldPage's "Import to" picker. Inlined here to avoid widening the
// shared API module for one consumer.

interface VirtualPrinterCardProps {
  printer: VirtualPrinterConfig;
  models: Record<string, string>;
  // Serial family per model code, shown for codes that share a display name (H2C: O1C / O1C2).
  modelSerialPrefixes?: Record<string, string>;
  // Collapsed by default: with several virtual printers the page stays a list.
  defaultExpanded?: boolean;
}

/** Whether the codes called ``name`` are told apart by their serial (H2C: O1C 094, O1C2 31B). */
function serialTellsApart(models: Record<string, string>, prefixes: Record<string, string>, name: string | undefined): boolean {
  if (!name) return false;
  const families = new Set<string | undefined>(Object.entries(models).filter(([, n]) => n === name).map(([code]) => prefixes[code]));
  return families.size > 1 && !families.has(undefined);
}

/** The model code for a printer's display name, by its serial when several codes share the name. */
function modelCodeFor(models: Record<string, string>, prefixes: Record<string, string>, name: string, serial: string | undefined): string | undefined {
  const codes = Object.entries(models).filter(([, n]) => n === name).map(([code]) => code);
  if (serial && codes.length > 1) {
    const bySerial = codes.find((code) => prefixes[code] && serial.toUpperCase().startsWith(prefixes[code]));
    if (bySerial) return bySerial;
  }
  return codes[0];
}

export function VirtualPrinterCard({ printer, models, modelSerialPrefixes = {}, defaultExpanded = false }: VirtualPrinterCardProps) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { showToast } = useToast();

  const [expanded, setExpanded] = useState(defaultExpanded);
  const [localEnabled, setLocalEnabled] = useState(printer.enabled);
  const [localName, setLocalName] = useState(printer.name);
  const [localAccessCode, setLocalAccessCode] = useState('');
  const [localMode, setLocalMode] = useState<LocalMode>(
    ((['print_queue', 'auto_queue', 'file_manager', 'proxy'] as readonly string[]).includes(printer.mode) ? printer.mode : 'file_manager') as LocalMode
  );
  const [localTargetPrinterId, setLocalTargetPrinterId] = useState<number | null>(printer.target_printer_id);
  const [localTargetFolderId, setLocalTargetFolderId] = useState<number | null>(printer.target_folder_id);
  const [localBindIp, setLocalBindIp] = useState(printer.bind_ip || '');
  const [localRemoteInterfaceIp, setLocalRemoteInterfaceIp] = useState(printer.remote_interface_ip || '');
  const [localModel, setLocalModel] = useState(printer.model || '');
  const [localNozzleDiameter, setLocalNozzleDiameter] = useState(printer.nozzle_diameter ?? '0.4');
  const [localNozzleFlow, setLocalNozzleFlow] = useState(printer.nozzle_flow ?? 'standard');
  const [localAutoDispatch, setLocalAutoDispatch] = useState(printer.auto_dispatch ?? true);
  const [localQueueForceColorMatch, setLocalQueueForceColorMatch] = useState(printer.queue_force_color_match ?? false);
  const [localGcodeInjection, setLocalGcodeInjection] = useState(printer.gcode_injection ?? false);
  const [localSaveAmsMapping, setLocalSaveAmsMapping] = useState(printer.save_ams_mapping ?? false);
  const [localSendToLibrary, setLocalSendToLibrary] = useState(printer.send_to_library ?? false);
  const [localTailscaleDisabled, setLocalTailscaleDisabled] = useState(printer.tailscale_disabled ?? true);
  const [showAccessCode, setShowAccessCode] = useState(false);
  const [pendingAction, setPendingAction] = useState<string | null>(null);
  const [showDeleteConfirm, setShowDeleteConfirm] = useState(false);
  const [showDiagnostic, setShowDiagnostic] = useState(false);

  // Sync local state when props change (e.g., after backend auto-disable)
  useEffect(() => {
    if (!pendingAction) {
      setLocalEnabled(printer.enabled);
      setLocalMode(((['print_queue', 'auto_queue', 'file_manager', 'proxy'] as readonly string[]).includes(printer.mode) ? printer.mode : 'file_manager') as LocalMode);
      setLocalName(printer.name);
      setLocalTargetPrinterId(printer.target_printer_id);
      setLocalTargetFolderId(printer.target_folder_id);
      setLocalBindIp(printer.bind_ip || '');
      setLocalRemoteInterfaceIp(printer.remote_interface_ip || '');
      setLocalModel(printer.model || '');
      setLocalNozzleDiameter(printer.nozzle_diameter ?? '0.4');
      setLocalNozzleFlow(printer.nozzle_flow ?? 'standard');
      setLocalAutoDispatch(printer.auto_dispatch ?? true);
      setLocalQueueForceColorMatch(printer.queue_force_color_match ?? false);
      setLocalGcodeInjection(printer.gcode_injection ?? false);
      setLocalSaveAmsMapping(printer.save_ams_mapping ?? false);
      setLocalSendToLibrary(printer.send_to_library ?? false);
      setLocalTailscaleDisabled(printer.tailscale_disabled ?? true);
    }
  }, [printer, pendingAction]);

  // Fetch printers for dropdown
  const { data: printers } = useQuery({
    queryKey: ['printers'],
    queryFn: api.getPrinters,
  });
  const { data: modelMatrix } = useQuery({
    queryKey: ['modelCompatibility'], queryFn: api.getModelCompatibility, staleTime: 60 * 60 * 1000,
  });
  const statusQueries = useQueries({
    queries: (printers ?? []).map((physical) => ({
      queryKey: ['printerStatus', physical.id],
      queryFn: ({ signal }: { signal: AbortSignal }) => api.getPrinterStatus(physical.id, signal),
      staleTime: 5000,
    })),
  });
  const effectiveModel = (id: number, physical: string | null) =>
    statusQueries[(printers ?? []).findIndex((candidate) => candidate.id === id)]?.data?.effective_model || physical;

  // Fetch network interfaces
  const { data: networkInterfaces } = useQuery({
    queryKey: ['network-interfaces'],
    queryFn: () => api.getNetworkInterfaces().then(res => res.interfaces),
  });

  // Library folders for the per-VP destination picker (m040). Read-only
  // external folders are filtered out before render — VP can't write there.
  const { data: libraryFolders } = useQuery({
    queryKey: ['library-folders'],
    queryFn: () => api.getLibraryFolders(),
    // Only meaningful for non-proxy VPs that actually receive files.
    enabled: localMode !== 'proxy',
  });

  // Host-level Tailscale identity (#1070 post-rip-out). Surfaces the IP +
  // MagicDNS hostname when the per-VP toggle is ON, so users know what to
  // paste into the slicer's Add Printer dialog. Cert-trust is unaffected
  // (always self-signed). Only fetched when the toggle is on so installs
  // without Tailscale don't spam the binary lookup.
  const { data: tailscaleStatus } = useQuery({
    queryKey: ['vp-tailscale-status'],
    queryFn: multiVirtualPrinterApi.getTailscaleStatus,
    enabled: !localTailscaleDisabled,
    refetchInterval: 30_000,
  });

  const updateMutation = useMutation({
    mutationFn: (data: Parameters<typeof multiVirtualPrinterApi.update>[1]) =>
      multiVirtualPrinterApi.update(printer.id, data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['virtual-printers'] });
      showToast(t('virtualPrinter.toast.updated'));
      setPendingAction(null);
    },
    onError: (error: Error) => {
      showToast(error.message || t('virtualPrinter.toast.failedToUpdate'), 'error');
      setLocalEnabled(printer.enabled);
      setLocalMode(((['print_queue', 'auto_queue', 'file_manager', 'proxy'] as readonly string[]).includes(printer.mode) ? printer.mode : 'file_manager') as LocalMode);
      setLocalTargetPrinterId(printer.target_printer_id);
      setLocalBindIp(printer.bind_ip || '');
      setPendingAction(null);
    },
  });

  const deleteMutation = useMutation({
    mutationFn: () => multiVirtualPrinterApi.remove(printer.id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['virtual-printers'] });
      showToast(t('virtualPrinter.toast.deleted'));
      setShowDeleteConfirm(false);
    },
    onError: (error: Error) => {
      showToast(error.message || t('virtualPrinter.toast.failedToDelete'), 'error');
      setShowDeleteConfirm(false);
    },
  });

  const handleToggleEnabled = (e: React.MouseEvent) => {
    e.stopPropagation();
    const newEnabled = !localEnabled;
    if (newEnabled) {
      if (!localBindIp) {
        showToast(t('virtualPrinter.toast.bindIpRequired'), 'error');
        return;
      }
      if (localMode === 'proxy') {
        if (!localTargetPrinterId) {
          showToast(t('virtualPrinter.toast.targetPrinterRequired'), 'error');
          return;
        }
      } else {
        if (!localAccessCode && !printer.access_code_set) {
          showToast(t('virtualPrinter.toast.accessCodeRequired'), 'error');
          return;
        }
      }
    }
    setLocalEnabled(newEnabled);
    setPendingAction('toggle');
    updateMutation.mutate({ enabled: newEnabled });
  };

  const handleNameChange = () => {
    if (!localName.trim()) return;
    setPendingAction('name');
    updateMutation.mutate({ name: localName.trim() });
  };

  const handleAccessCodeChange = () => {
    if (!localAccessCode) {
      showToast(t('virtualPrinter.toast.accessCodeEmpty'), 'error');
      return;
    }
    if (localAccessCode.length !== 8) {
      showToast(t('virtualPrinter.toast.accessCodeLength'), 'error');
      return;
    }
    setPendingAction('accessCode');
    updateMutation.mutate({ access_code: localAccessCode });
    setLocalAccessCode('');
  };

  const handleModeChange = (mode: LocalMode) => {
    setLocalMode(mode);
    setPendingAction('mode');
    // The target also owns mirroring and command forwarding in auto mode.
    // Only the explicit Unbind action removes it.
    updateMutation.mutate({ mode });
  };

  const handleClearTargetPrinter = () => {
    setLocalTargetPrinterId(null);
    setPendingAction('targetPrinter');
    if (localMode === 'print_queue' && localAutoDispatch) {
      setLocalAutoDispatch(false);
      updateMutation.mutate({ clear_target_printer: true, auto_dispatch: false });
    } else {
      updateMutation.mutate({ clear_target_printer: true });
    }
  };

  const handleModelChange = (model: string) => {
    setLocalModel(model);
    setPendingAction('model');
    // If a target is picked and its model no longer matches the new VP model,
    // clear the target so the two fields can't disagree.
    const expectedDisplay = models[model];
    const currentTarget = printers?.find((p) => p.id === localTargetPrinterId);
    if (
      localTargetPrinterId !== null
      && currentTarget
      && expectedDisplay
      && currentTarget.model
      && modelCompatibility(expectedDisplay, effectiveModel(currentTarget.id, currentTarget.model), modelMatrix?.models) !== 'exact'
      && modelCompatibility(expectedDisplay, effectiveModel(currentTarget.id, currentTarget.model), modelMatrix?.models) !== 'compatible'
    ) {
      setLocalTargetPrinterId(null);
      updateMutation.mutate({ model, clear_target_printer: true });
      return;
    }
    updateMutation.mutate({ model });
  };

  const handleTargetPrinterChange = (printerId: number) => {
    const picked = printers?.find((p) => p.id === printerId);
    // The new target's access code becomes this VP's access code on the backend
    // write. If the slicer was already bound with the old code it has to rebind;
    // flag it so the user isn't left confused (#—).
    const previousCode = printers?.find((p) => p.id === localTargetPrinterId)?.access_code;
    const nextCode = picked?.access_code;
    const rebindOpts = {
      onSuccess: () => {
        if (previousCode && nextCode && previousCode !== nextCode) {
          showToast(t('virtualPrinter.toast.targetCodeChangedRebind'), 'info');
        }
      },
    };
    setLocalTargetPrinterId(printerId);
    setPendingAction('targetPrinter');
    // Inherit VP model from the picked printer when it differs (so the
    // Printer Model dropdown can stay in sync without a second click).
    if (picked?.model && modelCompatibility(models[localModel], effectiveModel(picked.id, picked.model), modelMatrix?.models) !== 'compatible') {
      const matchingCode = modelCodeFor(models, modelSerialPrefixes, picked.model, picked.serial_number);
      if (matchingCode && matchingCode !== localModel) {
        setLocalModel(matchingCode);
        updateMutation.mutate({ target_printer_id: printerId, model: matchingCode }, rebindOpts);
        return;
      }
    }
    updateMutation.mutate({ target_printer_id: printerId }, rebindOpts);
  };

  const handleTargetFolderChange = (id: number | null) => {
    setPendingAction('targetFolder');
    if (id === null) {
      // Library root — explicit clear (Pydantic can't tell "absent" from "null").
      setLocalTargetFolderId(null);
      updateMutation.mutate({ clear_target_folder: true });
      return;
    }
    setLocalTargetFolderId(id);
    updateMutation.mutate({ target_folder_id: id });
  };

  const handleRemoteInterfaceChange = (ip: string) => {
    setLocalRemoteInterfaceIp(ip);
    setPendingAction('remoteInterface');
    updateMutation.mutate({ remote_interface_ip: ip });
  };

  const isRunning = printer.status?.running || false;
  const isStopping = printer.status?.runtime_state === 'stopping';
  // For status badge: collapse auto_queue → queue (UI shows them as one mode + toggle).
  const displayMode: DisplayMode = localMode === 'auto_queue' ? 'print_queue' : (localMode as DisplayMode);
  const modeLabel = t(`virtualPrinter.mode.${MODE_LABELS[displayMode] || 'fileManager'}`);
  const targetPrinter = printers?.find(p => p.id === localTargetPrinterId);
  const targetPrinterName = targetPrinter?.name;
  // With a target, a non-proxy VP's access code is the target's (the backend
  // force-inherits it, as upstream does). It began because the camera passed the
  // slicer's auth bytes through; the camera bridge now signs in with the printer's
  // own code, so the reason is upstream parity. Surface it read-only.
  const inheritsAccessCodeFromTarget = !!localTargetPrinterId;
  const inheritedAccessCode = inheritsAccessCodeFromTarget ? (targetPrinter?.access_code ?? '') : '';

  return (
    <>
      {/*
        Clip at the border as a backstop, so a value longer than anything
        anticipated above lands inside the card instead of on the page
        background. ⚠️ Scoped here rather than added to `Card` itself: half the
        cards in the app render dropdowns and menus that deliberately paint
        outside their bounds, and this one has none.
      */}
      <Card className="overflow-hidden">
        {/* Collapsed header - always visible, clickable to expand */}
        <div
          className="px-4 py-3 flex items-center gap-3 cursor-pointer select-none"
          onClick={() => setExpanded(!expanded)}
        >
          <button
            type="button"
            className="text-bambu-gray flex-shrink-0"
            aria-expanded={expanded}
            aria-label={expanded ? t('common.collapse') : t('common.expand')}
          >
            {expanded
              ? <ChevronDown className="w-4 h-4" />
              : <ChevronRight className="w-4 h-4" />
            }
          </button>
          <span className={`w-2 h-2 rounded-full flex-shrink-0 ${isRunning ? 'bg-green-400 animate-pulse' : 'bg-gray-500'}`} />
          {isStopping && <span className="text-xs text-amber-400">{t('virtualPrinter.stoppingUnproven')}</span>}
          {/*
            ⚠️ Metadata WRAPS rather than overflowing. Every item in this row
            used to be `flex-shrink-0`, so nothing could give and the row was as
            wide as its contents — which the Card does not clip, so the last IP
            and the enable toggle were painted outside the card's border. The
            name's `truncate` did not save it either: a flex item defaults to
            `min-width: auto`, so it could not shrink below its text and the
            ellipsis never engaged (`flex-shrink-0 truncate` on the target name
            was self-cancelling for the same reason).

            It takes three things at once to overflow, which is why it needs a
            two-subnet setup to see: bind_ip and remote_interface_ip are both set
            only when BamDude and the printer are on different subnets, a printer
            adopted without a name is called "Printer at <ip>" (25 characters of
            unbreakable text), and the cards sit in a multi-column grid.

            Wrapping, not truncating: these addresses are what the page exists to
            show, so hiding them behind an ellipsis trades one bug for a quieter
            one.
          */}
          <div className="flex-1 min-w-0 flex flex-wrap items-center gap-x-3 gap-y-1">
            <span className="text-white font-medium truncate max-w-full">{printer.name}</span>
            <span className="text-xs text-bambu-gray flex-shrink-0">{modeLabel}</span>
            {printer.model_name && (
              <span className="text-xs text-bambu-gray flex-shrink-0">{printer.model_name}</span>
            )}
            {targetPrinterName && (
              <span className="text-xs text-bambu-gray truncate max-w-full">
                {localMode === 'proxy' && <ArrowRightLeft className="w-3 h-3 inline mr-1" />}
                {targetPrinterName}
              </span>
            )}
            {localBindIp && (
              <span className="text-[10px] text-bambu-gray flex-shrink-0 font-mono">{localBindIp}</span>
            )}
            {localRemoteInterfaceIp && (
              <span className="text-[10px] text-bambu-gray flex-shrink-0 font-mono">{localRemoteInterfaceIp}</span>
            )}
          </div>
          <div className="ml-auto flex items-center gap-2 flex-shrink-0" onClick={(e) => e.stopPropagation()}>
            <button
              onClick={handleToggleEnabled}
              disabled={pendingAction === 'toggle'}
              className={`relative w-10 h-5 rounded-full transition-colors ${
                localEnabled ? 'bg-bambu-green' : 'bg-bambu-dark-tertiary'
              } ${pendingAction === 'toggle' ? 'opacity-50' : ''}`}
            >
              <span
                className={`absolute top-0.5 left-0.5 w-4 h-4 bg-white rounded-full transition-transform ${
                  localEnabled ? 'translate-x-5' : ''
                }`}
              />
            </button>
          </div>
        </div>

        {/* Expanded content */}
        {expanded && (
          <CardContent className="pt-0 space-y-4">
            <div className="border-t border-bambu-dark-tertiary" />

            {/* Name + delete */}
            <div className="flex items-center gap-2">
              <input
                type="text"
                value={localName}
                onChange={(e) => setLocalName(e.target.value)}
                onBlur={handleNameChange}
                onKeyDown={(e) => e.key === 'Enter' && handleNameChange()}
                className="flex-1 text-sm text-white bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-md px-3 py-1.5 focus:border-bambu-green focus:outline-none"
              />
              <span className="text-xs text-bambu-gray font-mono">{printer.serial}</span>
              <button
                onClick={() => setShowDiagnostic(true)}
                className="p-1.5 text-bambu-gray hover:text-bambu-green transition-colors flex-shrink-0"
                aria-label={t('vpDiagnostic.runButton')} data-hint={t('vpDiagnostic.runButton')}
              >
                <Stethoscope className="w-4 h-4" />
              </button>
              <button
                onClick={() => setShowDeleteConfirm(true)}
                className="p-1.5 text-bambu-gray hover:text-red-600 dark:hover:text-red-400 transition-colors"
                aria-label={t('common.delete')} data-hint={t('common.delete')}
              >
                <Trash2 className="w-4 h-4" />
              </button>
            </div>

            {/* Mode */}
            <div>
              <div className="text-white text-sm font-medium mb-2">{t('virtualPrinter.mode.title')}</div>
              <div className="grid grid-cols-2 gap-2">
                {DISPLAY_MODES.map((mode) => {
                  // Queue radio is highlighted for both print_queue and auto_queue;
                  // the toggle below splits between them.
                  const isSelected = mode === 'print_queue'
                    ? (localMode === 'print_queue' || localMode === 'auto_queue')
                    : localMode === mode;
                  return (
                    <button
                      key={mode}
                      onClick={() => handleModeChange(mode)}
                      disabled={pendingAction === 'mode'}
                      className={`p-2 rounded-lg border text-left transition-colors ${
                        isSelected
                          ? mode === 'proxy'
                            ? 'border-blue-500 bg-blue-500/10'
                            : 'border-bambu-green bg-bambu-green/10'
                          : 'border-bambu-dark-tertiary hover:border-bambu-gray'
                      }`}
                    >
                      <div className="flex items-center gap-1.5 text-white text-xs font-medium">
                        {mode === 'proxy' && <ArrowRightLeft className="w-3 h-3" />}
                        {t(`virtualPrinter.mode.${MODE_LABELS[mode]}`)}
                      </div>
                      <div className="text-[10px] text-bambu-gray">
                        {t(`virtualPrinter.mode.${MODE_LABELS[mode]}Desc`)}
                      </div>
                    </button>
                  );
                })}
              </div>
            </div>

            {/* Auto-dispatch toggle - print_queue + auto_queue both use it for manual_start */}
            {(localMode === 'print_queue' || localMode === 'auto_queue') && (() => {
              // Auto-dispatch in print_queue mode without a Target Printer is unsafe —
              // uploads have nowhere to land automatically. Block + warn.
              const autoDispatchBlocked = localMode === 'print_queue' && localTargetPrinterId === null;
              return (
                <div className="pt-2 border-t border-bambu-dark-tertiary">
                  <div className="flex items-center justify-between">
                    <div>
                      <div className="text-white text-sm font-medium">{t('virtualPrinter.autoDispatch.title')}</div>
                      <div className="text-[10px] text-bambu-gray">{t('virtualPrinter.autoDispatch.description')}</div>
                    </div>
                    <button
                      onClick={() => {
                        if (autoDispatchBlocked && !localAutoDispatch) {
                          // Trying to turn it on while blocked — show warning, don't request.
                          showToast(t('virtualPrinter.autoDispatch.requiresTargetOrAuto'), 'error');
                          return;
                        }
                        const newVal = !localAutoDispatch;
                        setLocalAutoDispatch(newVal);
                        setPendingAction('autoDispatch');
                        updateMutation.mutate({ auto_dispatch: newVal });
                      }}
                      disabled={pendingAction === 'autoDispatch' || (autoDispatchBlocked && !localAutoDispatch)}
                      className={`relative w-10 h-5 rounded-full transition-colors flex-shrink-0 ${
                        localAutoDispatch ? 'bg-bambu-green' : 'bg-bambu-dark-tertiary'
                      } ${pendingAction === 'autoDispatch' || (autoDispatchBlocked && !localAutoDispatch) ? 'opacity-50 cursor-not-allowed' : ''}`}
                    >
                      <span
                        className={`absolute top-0.5 left-0.5 w-4 h-4 bg-white rounded-full transition-transform ${
                          localAutoDispatch ? 'translate-x-5' : ''
                        }`}
                      />
                    </button>
                  </div>
                  {autoDispatchBlocked && (
                    <div className="mt-2 flex items-start gap-2 p-2 rounded bg-yellow-500/10 border border-yellow-500/30">
                      <AlertTriangle className="w-4 h-4 text-yellow-600 dark:text-yellow-400 flex-shrink-0 mt-0.5" />
                      <p className="text-xs text-yellow-700 dark:text-yellow-400">
                        {localAutoDispatch
                          ? t('virtualPrinter.autoDispatch.activeButUnsafe')
                          : t('virtualPrinter.autoDispatch.requiresTargetOrAuto')}
                      </p>
                    </div>
                  )}
                </div>
              );
            })()}

            {/* «Send» goes to the library (#153): Print in the slicer queues the file as this mode
                says; Send only stores it in the library. */}
            {(localMode === 'print_queue' || localMode === 'auto_queue') && (
              <div className="pt-2 border-t border-bambu-dark-tertiary">
                <div className="flex items-center justify-between">
                  <div>
                    <div className="text-white text-sm font-medium">{t('virtualPrinter.sendToLibrary.title')}</div>
                    <div className="text-[10px] text-bambu-gray">{t('virtualPrinter.sendToLibrary.description')}</div>
                  </div>
                  <button
                    role="switch"
                    aria-checked={localSendToLibrary}
                    aria-label={t('virtualPrinter.sendToLibrary.title')}
                    onClick={() => {
                      const newVal = !localSendToLibrary;
                      setLocalSendToLibrary(newVal);
                      setPendingAction('sendToLibrary');
                      updateMutation.mutate({ send_to_library: newVal });
                    }}
                    disabled={pendingAction === 'sendToLibrary'}
                    className={`relative w-10 h-5 rounded-full transition-colors flex-shrink-0 ${
                      localSendToLibrary ? 'bg-bambu-green' : 'bg-bambu-dark-tertiary'
                    } ${pendingAction === 'sendToLibrary' ? 'opacity-50 cursor-not-allowed' : ''}`}
                  >
                    <span
                      className={`absolute top-0.5 left-0.5 w-4 h-4 bg-white rounded-full transition-transform ${
                        localSendToLibrary ? 'translate-x-5' : ''
                      }`}
                    />
                  </button>
                </div>
              </div>
            )}

            {/* Force colour match — auto_queue only (#1188). When on, the VP intake
                lifts per-slot type+color from each 3MF and pins them as
                force_color_match overrides on the queue row, so the eligibility
                scheduler refuses printers loaded with the right material in the
                wrong colour. Default off preserves legacy types-only routing. */}
            {localMode === 'auto_queue' && (
              <div className="pt-2 border-t border-bambu-dark-tertiary">
                <div className="flex items-center justify-between">
                  <div>
                    <div className="text-white text-sm font-medium">{t('virtualPrinter.queueForceColorMatch.title')}</div>
                    <div className="text-[10px] text-bambu-gray">{t('virtualPrinter.queueForceColorMatch.description')}</div>
                  </div>
                  <button
                    onClick={() => {
                      const newVal = !localQueueForceColorMatch;
                      setLocalQueueForceColorMatch(newVal);
                      setPendingAction('queueForceColorMatch');
                      updateMutation.mutate({ queue_force_color_match: newVal });
                    }}
                    disabled={pendingAction === 'queueForceColorMatch'}
                    className={`relative w-10 h-5 rounded-full transition-colors flex-shrink-0 ${
                      localQueueForceColorMatch ? 'bg-bambu-green' : 'bg-bambu-dark-tertiary'
                    } ${pendingAction === 'queueForceColorMatch' ? 'opacity-50 cursor-not-allowed' : ''}`}
                  >
                    <span
                      className={`absolute top-0.5 left-0.5 w-4 h-4 bg-white rounded-full transition-transform ${
                        localQueueForceColorMatch ? 'translate-x-5' : ''
                      }`}
                    />
                  </button>
                </div>
              </div>
            )}

            {/* Save the slicer's AMS pick — queue modes only (#2700). Two spools
                of the same red PLA are indistinguishable in the file, so a
                mapping derived from static type+colour cannot honour the slot
                the user chose in Bambu Studio. When on, that resolved pick is
                stored on the queue item and used as-is.

                ⚠️ It is a trade, and the description says so: a stored mapping
                makes the dispatcher skip its own slot computation, which is
                where prefer-lowest-filament, the AMS-Backup gate, the
                inventory-remain overrides and FTS routing live. */}
            {(localMode === 'print_queue' || localMode === 'auto_queue') && (
              <div className="pt-2 border-t border-bambu-dark-tertiary">
                <div className="flex items-center justify-between">
                  <div>
                    <div className="text-white text-sm font-medium">{t('virtualPrinter.saveAmsMapping.title')}</div>
                    <div className="text-[10px] text-bambu-gray">{t('virtualPrinter.saveAmsMapping.description')}</div>
                  </div>
                  <button
                    onClick={() => {
                      const newVal = !localSaveAmsMapping;
                      setLocalSaveAmsMapping(newVal);
                      setPendingAction('saveAmsMapping');
                      updateMutation.mutate({ save_ams_mapping: newVal });
                    }}
                    disabled={pendingAction === 'saveAmsMapping'}
                    className={`relative w-10 h-5 rounded-full transition-colors flex-shrink-0 ${
                      localSaveAmsMapping ? 'bg-bambu-green' : 'bg-bambu-dark-tertiary'
                    } ${pendingAction === 'saveAmsMapping' ? 'opacity-50 cursor-not-allowed' : ''}`}
                  >
                    <span
                      className={`absolute top-0.5 left-0.5 w-4 h-4 bg-white rounded-full transition-transform ${
                        localSaveAmsMapping ? 'translate-x-5' : ''
                      }`}
                    />
                  </button>
                </div>
              </div>
            )}

            {/* Auto-print G-code injection — both queue modes (#1516). When on,
                files this VP queues carry gcode_injection=True so the dispatcher
                splices the per-model start/end snippets. No-op unless snippets
                exist for the target model. */}
            {(localMode === 'print_queue' || localMode === 'auto_queue') && (
              <div className="pt-2 border-t border-bambu-dark-tertiary">
                <div className="flex items-center justify-between">
                  <div>
                    <div className="text-white text-sm font-medium">{t('virtualPrinter.gcodeInjection.title')}</div>
                    <div className="text-[10px] text-bambu-gray">{t('virtualPrinter.gcodeInjection.description')}</div>
                  </div>
                  <button
                    onClick={() => {
                      const newVal = !localGcodeInjection;
                      setLocalGcodeInjection(newVal);
                      setPendingAction('gcodeInjection');
                      updateMutation.mutate({ gcode_injection: newVal });
                    }}
                    disabled={pendingAction === 'gcodeInjection'}
                    className={`relative w-10 h-5 rounded-full transition-colors flex-shrink-0 ${
                      localGcodeInjection ? 'bg-bambu-green' : 'bg-bambu-dark-tertiary'
                    } ${pendingAction === 'gcodeInjection' ? 'opacity-50 cursor-not-allowed' : ''}`}
                  >
                    <span
                      className={`absolute top-0.5 left-0.5 w-4 h-4 bg-white rounded-full transition-transform ${
                        localGcodeInjection ? 'translate-x-5' : ''
                      }`}
                    />
                  </button>
                </div>
              </div>
            )}

            {/* Auto-select printer toggle — only when Queue mode is picked.
                Splits print_queue (specific / least busy) vs auto_queue (router). */}
            {(localMode === 'print_queue' || localMode === 'auto_queue') && (
              <div className="pt-2 border-t border-bambu-dark-tertiary">
                <div className="flex items-center justify-between">
                  <div>
                    <div className="text-white text-sm font-medium">{t('virtualPrinter.autoSelectPrinter.title')}</div>
                    <div className="text-[10px] text-bambu-gray">{t('virtualPrinter.autoSelectPrinter.description')}</div>
                  </div>
                  <button
                    onClick={() => {
                      const next: LocalMode = localMode === 'auto_queue' ? 'print_queue' : 'auto_queue';
                      handleModeChange(next);
                    }}
                    disabled={pendingAction === 'mode'}
                    className={`relative w-10 h-5 rounded-full transition-colors flex-shrink-0 ${
                      localMode === 'auto_queue' ? 'bg-bambu-green' : 'bg-bambu-dark-tertiary'
                    } ${pendingAction === 'mode' ? 'opacity-50' : ''}`}
                  >
                    <span
                      className={`absolute top-0.5 left-0.5 w-4 h-4 bg-white rounded-full transition-transform ${
                        localMode === 'auto_queue' ? 'translate-x-5' : ''
                      }`}
                    />
                  </button>
                </div>
              </div>
            )}

            {/* Printer Model - for non-proxy modes */}
            {localMode !== 'proxy' && (
              <div className="pt-2 border-t border-bambu-dark-tertiary">
                <div className="text-white text-sm font-medium mb-1">{t('virtualPrinter.model.title')}</div>
                <p className="text-xs text-bambu-gray mb-2">{t('virtualPrinter.model.description')}</p>
                <Select
                  size="sm"
                  tone="raised"
                  className="w-full"
                  value={localModel}
                  onChange={(e) => handleModelChange(e.target.value)}
                  disabled={pendingAction === 'model'}
                >
                  {Object.entries(models).map(([code, name]) => (
                    <option key={code} value={code}>
                      {serialTellsApart(models, modelSerialPrefixes, name)
                        ? t('virtualPrinter.model.optionSerial', { name, code, prefix: modelSerialPrefixes[code] })
                        : `${name} (${code})`}
                    </option>
                  ))}
                </Select>
                {serialTellsApart(models, modelSerialPrefixes, models[localModel]) && (
                  <p className="text-xs text-bambu-gray mt-1" data-testid="vp-model-same-name-hint">
                    {t('virtualPrinter.model.sameNameHint', { menu: t('printers.printerInformation') })}
                  </p>
                )}
              </div>
            )}

            {localTargetPrinterId !== null ? (
              <div className="space-y-2">
                <p className="text-sm text-white">{t('virtualPrinter.nozzle.fromPrinter', { name: targetPrinterName ?? `#${localTargetPrinterId}` })}</p>
                <Button variant="secondary" onClick={handleClearTargetPrinter} disabled={pendingAction !== null}>
                  {t('virtualPrinter.nozzle.unbind')}
                </Button>
                {localMode === 'print_queue' && localAutoDispatch && (
                  <p className="text-xs text-bambu-gray">{t('virtualPrinter.nozzle.unbindAutoStart')}</p>
                )}
              </div>
            ) : localMode !== 'proxy' && (
              <VirtualPrinterNozzleFields diameter={localNozzleDiameter} flow={localNozzleFlow}
                mainOnly={isDualNozzleModel(models[localModel])} disabled={pendingAction !== null}
                onDiameterChange={(value) => {
                  setLocalNozzleDiameter(value);
                  setPendingAction('nozzle');
                  updateMutation.mutate({ nozzle_diameter: value });
                }}
                onFlowChange={(value) => {
                  setLocalNozzleFlow(value);
                  setPendingAction('nozzle');
                  updateMutation.mutate({ nozzle_flow: value });
                }} />
            )}
            <p className="text-xs text-bambu-gray">{t('virtualPrinter.nozzle.restartHint')}</p>

            {/* Proxy mode: hint about using target printer's access code */}
            {localMode === 'proxy' && (
              <div className="pt-2 border-t border-bambu-dark-tertiary">
                <div className="flex items-start gap-2 p-2 rounded bg-blue-50 border border-blue-300 dark:bg-blue-500/10 dark:border-blue-500/30">
                  <Info className="w-4 h-4 text-blue-600 dark:text-blue-400 flex-shrink-0 mt-0.5" />
                  <p className="text-xs text-bambu-gray">
                    {t('virtualPrinter.proxy.accessCodeHint')}
                  </p>
                </div>
              </div>
            )}

            {/* Access Code - only for non-proxy modes */}
            {localMode !== 'proxy' && (
              <div className="pt-2 border-t border-bambu-dark-tertiary">
                <div className="flex items-center gap-2 mb-2">
                  <div className="text-white text-sm font-medium">{t('virtualPrinter.accessCode.title')}</div>
                  {inheritsAccessCodeFromTarget ? (
                    <span className="flex items-center gap-1 text-xs text-blue-700 dark:text-blue-400">
                      <Info className="w-3 h-3" />
                      {t('virtualPrinter.accessCode.inheritedFromTarget')}
                    </span>
                  ) : printer.access_code_set ? (
                    <span className="flex items-center gap-1 text-xs text-green-700 dark:text-green-400">
                      <Check className="w-3 h-3" />
                      {t('virtualPrinter.accessCode.isSet')}
                    </span>
                  ) : (
                    <span className="flex items-center gap-1 text-xs text-yellow-700 dark:text-yellow-400">
                      <AlertTriangle className="w-3 h-3" />
                      {t('virtualPrinter.accessCode.notSet')}
                    </span>
                  )}
                </div>
                {inheritsAccessCodeFromTarget ? (
                  <>
                    <div className="relative">
                      <input
                        {...NO_AUTOFILL_SECRET}
                        type={showAccessCode ? 'text' : 'password'}
                        value={inheritedAccessCode}
                        readOnly
                        aria-label={t('virtualPrinter.accessCode.title')}
                        className="w-full bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-md px-3 py-1.5 text-white text-sm pr-10 font-mono opacity-90 cursor-default"
                      />
                      <button
                        onClick={() => setShowAccessCode(!showAccessCode)}
                        className="absolute right-2 top-1/2 -translate-y-1/2 text-bambu-gray hover:text-white"
                        aria-label={showAccessCode ? t('virtualPrinter.accessCode.hide') : t('virtualPrinter.accessCode.reveal')}
                      >
                        {showAccessCode ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
                      </button>
                    </div>
                    <p className="text-xs text-bambu-gray mt-1">
                      {t('virtualPrinter.accessCode.derivedFromTargetHint')}
                    </p>
                  </>
                ) : (
                  <>
                    <div className="flex gap-2">
                      <div className="relative flex-1">
                        <input
                          {...NO_AUTOFILL_SECRET}
                          type={showAccessCode ? 'text' : 'password'}
                          value={localAccessCode}
                          onChange={(e) => setLocalAccessCode(e.target.value)}
                          placeholder={printer.access_code_set ? t('virtualPrinter.accessCode.placeholderChange') : t('virtualPrinter.accessCode.placeholder')}
                          maxLength={8}
                          className="w-full bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-md px-3 py-1.5 text-white text-sm placeholder-bambu-gray pr-10 font-mono"
                        />
                        <button
                          onClick={() => setShowAccessCode(!showAccessCode)}
                          className="absolute right-2 top-1/2 -translate-y-1/2 text-bambu-gray hover:text-white"
                        >
                          {showAccessCode ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
                        </button>
                      </div>
                      <Button
                        onClick={handleAccessCodeChange}
                        disabled={!localAccessCode || pendingAction === 'accessCode'}
                        variant="primary"
                      >
                        {pendingAction === 'accessCode' ? <Loader2 className="w-4 h-4 animate-spin" /> : t('common.save')}
                      </Button>
                    </div>
                    {localAccessCode && (
                      <p className="text-xs text-bambu-gray mt-1">
                        <span className={localAccessCode.length === 8 ? 'text-green-700 dark:text-green-400' : 'text-yellow-700 dark:text-yellow-400'}>
                          {t('virtualPrinter.accessCode.charCount', { count: localAccessCode.length })}
                        </span>
                      </p>
                    )}
                  </>
                )}
                {/* Personal access codes (N37): a person may type their own instead. */}
                <p className="text-xs text-bambu-gray mt-1">{t('virtualPrinter.accessCode.personalHint')}</p>
              </div>
            )}

            {/* Target Library Folder (m040) — destination for files arriving
                via FTP. Hidden in proxy mode (proxy bypasses VP file handling
                entirely). Empty = library root. Read-only externals filtered
                out — VP can't write there. */}
            {localMode !== 'proxy' && (
              <div className="pt-2 border-t border-bambu-dark-tertiary">
                <div className="text-white text-sm font-medium mb-1">
                  {t('virtualPrinter.targetFolder.title')}
                </div>
                <p className="text-xs text-bambu-gray mb-2">
                  {t('virtualPrinter.targetFolder.description')}
                </p>
                <FolderTreeSelect
                  folders={libraryFolders}
                  value={localTargetFolderId}
                  onChange={handleTargetFolderChange}
                  rootLabel={t('virtualPrinter.targetFolder.root')}
                  disabled={pendingAction === 'targetFolder'}
                  className="w-full"
                  buttonClassName="w-full bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-md px-3 py-1.5 text-white text-sm cursor-pointer"
                />
              </div>
            )}

            {/* Target Printer — only meaningful for print_queue (specific or
                least-busy fallback) and proxy. Hidden in auto_queue (router picks)
                and file_manager (file isn't queued at all). */}
            {(localMode === 'print_queue' || localMode === 'proxy') && (() => {
              // Filter printer list by current VP model so only compatible
              // hardware is selectable. Empty model = show everything.
              const expectedDisplay = models[localModel];
              const filteredPrinters = (printers ?? []).filter(
                (p) => !expectedDisplay || !p.model || ['exact', 'compatible'].includes(
                  modelCompatibility(expectedDisplay, effectiveModel(p.id, p.model), modelMatrix?.models),
                ),
              );
              const noMatchingPrinters =
                expectedDisplay !== undefined && (printers?.length ?? 0) > 0 && filteredPrinters.length === 0;
              return (
                <div className="pt-2 border-t border-bambu-dark-tertiary">
                  <div className="text-white text-sm font-medium mb-2">
                    {t('virtualPrinter.targetPrinter.title')}
                    {expectedDisplay && (
                      <span className="text-bambu-gray font-normal ml-1">
                        ({t('virtualPrinter.targetPrinter.filteredBy', { model: expectedDisplay })})
                      </span>
                    )}
                  </div>
                  <div className="flex items-center gap-2">
                    <div className="relative flex-1">
                      <Select
                        size="sm"
                        tone="raised"
                        className="w-full"
                        value={localTargetPrinterId ?? ''}
                        onChange={(e) => {
                          if (e.target.value === '') {
                            // A queue VP without a target sends each job to the printer that fits it;
                            // a proxy needs one, so there the empty entry is only a prompt.
                            if (localMode === 'print_queue' && localTargetPrinterId !== null) handleClearTargetPrinter();
                            return;
                          }
                          const id = parseInt(e.target.value, 10);
                          if (!isNaN(id)) handleTargetPrinterChange(id);
                        }}
                        disabled={pendingAction === 'targetPrinter' || noMatchingPrinters}
                      >
                        <option value="">
                          {localMode === 'print_queue'
                            ? t('virtualPrinter.targetPrinter.anyOfModel', { model: expectedDisplay ?? localModel })
                            : t('virtualPrinter.targetPrinter.placeholder')}
                        </option>
                        {filteredPrinters.map((p) => (
                          <option key={p.id} value={p.id}>{p.name} ({p.ip_address})</option>
                        ))}
                      </Select>
                    </div>
                    {localTargetPrinterId !== null && (
                      <button
                        type="button"
                        onClick={handleClearTargetPrinter}
                        disabled={pendingAction === 'targetPrinter'}
                        aria-label={t('virtualPrinter.targetPrinter.clear')} data-hint={t('virtualPrinter.targetPrinter.clear')}
                        className="p-1.5 rounded-md border border-bambu-dark-tertiary hover:border-bambu-gray text-bambu-gray hover:text-white transition-colors disabled:opacity-50"
                      >
                        <X className="w-4 h-4" />
                      </button>
                    )}
                  </div>
                  {noMatchingPrinters && (
                    <p className="mt-1 text-xs text-yellow-700 dark:text-yellow-400">
                      {t('virtualPrinter.targetPrinter.noMatchForModel', { model: expectedDisplay })}
                    </p>
                  )}
                  {localMode === 'print_queue' && (
                    <p className="mt-1 text-xs text-bambu-gray" data-testid="vp-target-queue-hint">
                      {localTargetPrinterId !== null
                        ? t('virtualPrinter.targetPrinter.queueFixedHint')
                        : t('virtualPrinter.targetPrinter.queueAnyHint')}
                    </p>
                  )}
                </div>
              );
            })()}

            {/* Bind Interface */}
            <div className="pt-2 border-t border-bambu-dark-tertiary">
              <div className="text-white text-sm font-medium mb-1">{t('virtualPrinter.bindIp.title')}</div>
              <Select
                size="sm"
                tone="raised"
                className="w-full"
                value={localBindIp}
                onChange={(e) => {
                  setLocalBindIp(e.target.value);
                  setPendingAction('bindIp');
                  updateMutation.mutate({ bind_ip: e.target.value });
                }}
                disabled={pendingAction === 'bindIp'}
              >
                <option value="">{t('virtualPrinter.bindIp.placeholder')}</option>
                {networkInterfaces?.map((iface) => (
                  <option key={iface.ip} value={iface.ip}>
                    {iface.name} ({iface.ip}){iface.is_alias ? ` [${t('virtualPrinter.bindIp.alias')}]` : ''} - {iface.subnet}
                  </option>
                ))}
              </Select>
              <p className="text-xs text-bambu-gray mt-1">{t('virtualPrinter.bindIp.hint')}</p>
            </div>

            {/* Tailscale per-VP toggle (#1070) — informational only since the
                LE-cert rip-out. When enabled, the card fetches the host's
                Tailscale identity and shows the tailnet IP + MagicDNS name to
                paste into the slicer; certificates and SSDP are unaffected
                (trust still goes through the one-time bbl_ca.crt import). Off
                by default since most installs don't have Tailscale. */}
            <div className="pt-2 border-t border-bambu-dark-tertiary">
              <div className="flex items-center justify-between">
                <div>
                  <div className="text-white text-sm font-medium">
                    {t('virtualPrinter.tailscale.title')}
                  </div>
                  <div className="text-[10px] text-bambu-gray">
                    {t('virtualPrinter.tailscale.description')}
                  </div>
                </div>
                <button
                  onClick={() => {
                    const next = !localTailscaleDisabled;
                    setLocalTailscaleDisabled(next);
                    setPendingAction('tailscale');
                    updateMutation.mutate({ tailscale_disabled: next });
                  }}
                  disabled={pendingAction === 'tailscale'}
                  className={`relative w-10 h-5 rounded-full transition-colors flex-shrink-0 ${
                    !localTailscaleDisabled ? 'bg-bambu-green' : 'bg-bambu-dark-tertiary'
                  } ${pendingAction === 'tailscale' ? 'opacity-50' : ''}`}
                >
                  <span
                    className={`absolute top-0.5 left-0.5 w-4 h-4 bg-white rounded-full transition-transform ${
                      !localTailscaleDisabled ? 'translate-x-5' : ''
                    }`}
                  />
                </button>
              </div>
              {!localTailscaleDisabled && tailscaleStatus?.available && (
                <div className="mt-2 space-y-1.5 p-2 rounded bg-green-500/10 border border-green-500/30">
                  <p className="text-[11px] text-bambu-gray">{t('virtualPrinter.tailscale.pasteHint')}</p>
                  {tailscaleStatus.tailscale_ips.map((ip) => (
                    <div key={ip} className="flex items-center gap-2">
                      <code className="text-xs text-white font-mono flex-1 truncate">{ip}</code>
                      <button
                        onClick={async () => {
                          try {
                            await navigator.clipboard.writeText(ip);
                            showToast(t('virtualPrinter.tailscale.copied'), 'success');
                          } catch {
                            showToast(t('virtualPrinter.tailscale.copyFailed'), 'error');
                          }
                        }}
                        aria-label={t('virtualPrinter.tailscale.copyIp')} data-hint={t('virtualPrinter.tailscale.copyIp')}
                        className="p-1 rounded hover:bg-bambu-dark-tertiary text-bambu-gray hover:text-white transition-colors"
                      >
                        <Copy className="w-3.5 h-3.5" />
                      </button>
                    </div>
                  ))}
                  {tailscaleStatus.fqdn && (
                    <div className="flex items-center gap-2 pt-1 border-t border-green-500/20">
                      <code className="text-xs text-white font-mono flex-1 truncate">{tailscaleStatus.fqdn}</code>
                      <button
                        onClick={async () => {
                          try {
                            await navigator.clipboard.writeText(tailscaleStatus.fqdn);
                            showToast(t('virtualPrinter.tailscale.copied'), 'success');
                          } catch {
                            showToast(t('virtualPrinter.tailscale.copyFailed'), 'error');
                          }
                        }}
                        aria-label={t('virtualPrinter.tailscale.copyHostname')} data-hint={t('virtualPrinter.tailscale.copyHostname')}
                        className="p-1 rounded hover:bg-bambu-dark-tertiary text-bambu-gray hover:text-white transition-colors"
                      >
                        <Copy className="w-3.5 h-3.5" />
                      </button>
                    </div>
                  )}
                </div>
              )}
              {!localTailscaleDisabled && tailscaleStatus && !tailscaleStatus.available && (
                <div className="mt-2 flex items-start gap-2 p-2 rounded bg-yellow-500/10 border border-yellow-500/30">
                  <AlertTriangle className="w-4 h-4 text-yellow-600 dark:text-yellow-400 flex-shrink-0 mt-0.5" />
                  <p className="text-xs text-yellow-700 dark:text-yellow-400">
                    {tailscaleStatus.error || t('virtualPrinter.tailscale.unavailable')}
                  </p>
                </div>
              )}
            </div>

            {/* Remote Interface - always visible for configuration */}
            <div className="pt-2 border-t border-bambu-dark-tertiary">
              <div className="flex items-center gap-2 mb-1">
                <div className="text-white text-sm font-medium">{t('virtualPrinter.remoteInterface.title')}</div>
                {localRemoteInterfaceIp ? (
                  <span className="flex items-center gap-1 text-xs text-green-700 dark:text-green-400"><Check className="w-3 h-3" /></span>
                ) : (
                  <span className="flex items-center gap-1 text-xs text-bambu-gray" data-hint={t('virtualPrinter.remoteInterface.optional')}><Info className="w-3 h-3" /></span>
                )}
              </div>
              <Select
                size="sm"
                tone="raised"
                className="w-full"
                value={localRemoteInterfaceIp}
                onChange={(e) => handleRemoteInterfaceChange(e.target.value)}
                disabled={pendingAction === 'remoteInterface'}
              >
                <option value="">{t('virtualPrinter.remoteInterface.placeholder')}</option>
                {networkInterfaces?.map((iface) => (
                  <option key={iface.ip} value={iface.ip}>
                    {iface.name} ({iface.ip}) - {iface.subnet}
                  </option>
                ))}
              </Select>
            </div>
          </CardContent>
        )}
      </Card>

      {showDeleteConfirm && (
        <ConfirmModal
          title={t('virtualPrinter.deleteConfirm.title')}
          message={t('virtualPrinter.deleteConfirm.message', { name: printer.name })}
          variant="danger"
          confirmText={t('common.delete')}
          isLoading={deleteMutation.isPending}
          onConfirm={() => deleteMutation.mutate()}
          onCancel={() => setShowDeleteConfirm(false)}
        />
      )}

      {showDiagnostic && (
        <VirtualPrinterDiagnosticModal
          vpId={printer.id}
          vpName={printer.name}
          onClose={() => setShowDiagnostic(false)}
        />
      )}

    </>
  );
}
