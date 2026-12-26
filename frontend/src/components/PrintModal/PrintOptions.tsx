import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Settings, ChevronDown, ChevronUp, Flame } from 'lucide-react';
import type { CalibrationMode } from '../../api/client';
import type { PrintOptionsProps, PrintOptions as PrintOptionsType, PreheatOverride } from './types';
import { CalibrationModeControl } from './CalibrationModeControl';
import { MAX_CHAMBER_TEMP_C } from '../../utils/printer';

// Tri-state calibration steps (off/auto/on). ``capKey`` indexes the per-model
// autoCaps so the auto position only appears where firmware supports it.
const CALIBRATION_CONFIG = [
  { key: 'bed_levelling', labelKey: 'printModal.bedLeveling', descKey: 'printModal.bedLevelingDesc' },
  { key: 'flow_cali', labelKey: 'printModal.flowCalibration', descKey: 'printModal.flowCalibrationDesc' },
] as const;

// Dual-nozzle-only calibration (H2D/H2D Pro/H2C/X2D) — appended only when the
// selected printer(s) are dual-nozzle (#1682). The MQTT layer forces "skip" on
// single-nozzle machines regardless, so hiding it avoids a misleading no-op.
const DUAL_NOZZLE_CALIBRATION_CONFIG = [
  { key: 'nozzle_offset_cali', labelKey: 'printModal.nozzleOffsetCali', descKey: 'printModal.nozzleOffsetCaliDesc' },
] as const;

// Plain boolean toggles.
const TOGGLE_OPTIONS_CONFIG = [
  { key: 'layer_inspect', labelKey: 'printModal.layerInspection', descKey: 'printModal.layerInspectionDesc' },
  { key: 'timelapse', labelKey: 'printModal.timelapse', descKey: 'printModal.timelapseDesc' },
  { key: 'mesh_mode_fast_check', labelKey: 'printModal.meshModeFastCheck', descKey: 'printModal.meshModeFastCheckDesc' },
  { key: 'gcode_injection', labelKey: 'printModal.gcodeInjection', descKey: 'printModal.gcodeInjectionDesc' },
] as const;

/**
 * Print options toggle panel with collapsible UI.
 *
 * Shows the tri-state calibrations (bed levelling, flow; nozzle offset on
 * dual-nozzle machines) and the plain toggles above — layer inspection,
 * timelapse, quick vibration check and gcode injection.
 *
 * ⚠️ No vibration calibration here, despite what this said for a long time.
 * The MQTT command hardcodes `vibration_cali: false` for every print (see
 * `bambu_mqtt.py::start_print`) — per-print vibration is the standalone
 * calibration wizard's job — and the toggle that once lived here now drives a
 * start-gcode patch instead. A docstring promising an option the panel does
 * not render sends people looking for a control that is not there.
 */
export function PrintOptionsPanel({
  options,
  onChange,
  defaultExpanded = false,
  showDualNozzleOptions = false,
  autoCaps,
  supportedOptions,
  timelapseBlockers = [],
  selectedPrinterCount = 0,
  timelapseLowSpace = [],
  canChooseTimelapseStorage = false,
  onFreeTimelapseSpace,
  freeingTimelapseSpace = false,
}: PrintOptionsProps) {
  const { t } = useTranslation();
  const [isExpanded, setIsExpanded] = useState(defaultExpanded);

  const handleToggle = (key: keyof PrintOptionsType) => {
    onChange({ ...options, [key]: !options[key] });
  };

  const handleCalibrationMode = (key: keyof PrintOptionsType, mode: CalibrationMode) => {
    onChange({ ...options, [key]: mode });
  };

  const handlePreheatOverride = (next: PreheatOverride) => {
    onChange({
      ...options,
      preheat_override: next,
      // Clearing override→off also clears the chamber-target override so the
      // backend doesn't carry a stale value if the user re-enables later.
      ...(next === 'off' ? { preheat_chamber_target_override: null } : {}),
    });
  };

  const handlePreheatTarget = (raw: string) => {
    if (raw === '') {
      onChange({ ...options, preheat_chamber_target_override: null });
      return;
    }
    const parsed = parseInt(raw, 10);
    if (Number.isNaN(parsed)) return;
    onChange({
      ...options,
      preheat_chamber_target_override: Math.max(0, Math.min(MAX_CHAMBER_TEMP_C, parsed)),
    });
  };

  const calibrationOptions = showDualNozzleOptions
    ? [...CALIBRATION_CONFIG, ...DUAL_NOZZLE_CALIBRATION_CONFIG]
    : CALIBRATION_CONFIG;

  return (
    <div className="mb-4">
      <button
        type="button"
        onClick={() => setIsExpanded(!isExpanded)}
        className="flex items-center gap-2 text-sm text-bambu-gray hover:text-white transition-colors w-full"
      >
        <Settings className="w-4 h-4" />
        <span>{t('printModal.printOptions')}</span>
        {isExpanded ? (
          <ChevronUp className="w-4 h-4 ml-auto" />
        ) : (
          <ChevronDown className="w-4 h-4 ml-auto" />
        )}
      </button>
      {isExpanded && (
        <div className="mt-2 bg-bambu-dark rounded-lg p-3 space-y-2">
          {calibrationOptions.filter(({ key }) => supportedOptions?.[key] !== false).map(({ key, labelKey, descKey }) => (
            <CalibrationModeControl
              key={key}
              label={t(labelKey)}
              description={t(descKey)}
              value={options[key]}
              onChange={(mode) => handleCalibrationMode(key, mode)}
              autoSupported={autoCaps?.[key] ?? false}
            />
          ))}
          {TOGGLE_OPTIONS_CONFIG.filter(({ key }) => supportedOptions?.[key] !== false).map(({ key, labelKey, descKey }) => {
            /* ⚠️ Whether a printer can record at all is asked HERE, while a
               person is choosing printers and can do something about it — put a
               card in, pick a different machine, untick the box. The queue
               cannot: by the time an item dispatches there is nobody to ask, so
               that path only checks for free SPACE and pauses. */
            const blocked = key === 'timelapse' && timelapseBlockers.length > 0;
            const allBlocked = blocked && timelapseBlockers.length >= Math.max(1, selectedPrinterCount);
            return (
              <div key={key}>
                <label
                  className={`flex items-center justify-between gap-3 group ${
                    allBlocked ? 'cursor-not-allowed opacity-60' : 'cursor-pointer'
                  }`}
                >
                  <div className="min-w-0 flex-1">
                    <span className="text-sm text-white">{t(labelKey)}</span>
                    <p className="text-xs text-bambu-gray">{t(descKey)}</p>
                  </div>
                  <div
                    className={`relative w-10 h-5 rounded-full transition-colors flex-shrink-0 ${
                      options[key] ? 'bg-bambu-green' : 'bg-bambu-dark-tertiary'
                    }`}
                    onClick={() => !allBlocked && handleToggle(key)}
                  >
                    <div
                      className={`absolute top-0.5 w-4 h-4 rounded-full bg-white transition-transform ${
                        options[key] ? 'translate-x-5' : 'translate-x-0.5'
                      }`}
                    />
                  </div>
                </label>
                {blocked && (
                  /* Named, not counted: with several printers selected, which
                     ones cannot record is the whole of the useful information. */
                  <p className="text-[11px] text-amber-400 mt-1 leading-snug">
                    {timelapseBlockers
                      .map((b) => `${b.name} – ${t(`printModal.timelapseBlocked.${b.reason}`)}`)
                      .join('; ')}
                  </p>
                )}
                {key === 'timelapse' && options.timelapse && canChooseTimelapseStorage && (
                  /* BambuStudio's folder popup beside its own timelapse
                     checkbox. Rendered only where both media exist — with one
                     medium there is no question, and the backend takes the
                     fallback without asking. */
                  <div className="flex items-center gap-2 mt-2">
                    <span className="text-[11px] text-bambu-gray">
                      {t('printModal.timelapseStorage')}
                    </span>
                    {(['internal', 'external'] as const).map((target) => {
                      const active = (options.timelapse_storage ?? 'internal') === target;
                      return (
                        <button
                          key={target}
                          type="button"
                          onClick={() => onChange({ ...options, timelapse_storage: target })}
                          className={`px-2 h-6 rounded text-[10px] transition-colors ${
                            active
                              ? 'bg-bambu-green text-white'
                              : 'bg-bambu-dark-tertiary text-bambu-gray hover:text-white'
                          }`}
                        >
                          {t(`printModal.timelapseStorageOption.${target}`)}
                        </button>
                      );
                    })}
                  </div>
                )}
                {key === 'timelapse' &&
                  options.timelapse &&
                  timelapseLowSpace.map((p) => (
                    /* Offered only where the printer keeps timelapses itself —
                       that is the only storage this can manage. Nothing is
                       deleted without this click, and the printer chooses which
                       recording goes. */
                    <div key={p.printerId} className="flex items-center gap-2 mt-1">
                      <p className="text-[11px] text-amber-400 leading-snug flex-1 min-w-0">
                        {t('printModal.timelapseLowSpace', { printer: p.name })}
                      </p>
                      <button
                        type="button"
                        onClick={() => onFreeTimelapseSpace?.(p.printerId)}
                        disabled={freeingTimelapseSpace}
                        className="px-2 h-6 rounded bg-bambu-dark-tertiary text-[10px] text-bambu-gray hover:text-white disabled:opacity-40 shrink-0 transition-colors"
                      >
                        {t('printModal.timelapseFreeSpace')}
                      </button>
                    </div>
                  ))}
              </div>
            );
          })}

          {/* Preheat / heat-soak per-item override (#1468). Defaults to
              'inherit' which means the global Settings → Printing toggle
              decides. Forcing 'on' or 'off' overrides per-print; the chamber
              target override (optional °C input, visible when not 'off')
              bypasses the per-filament-type derivation. Bed preheat + soak
              applies to every model — only the chamber phase is model-gated,
              and that gating lives server-side — so this sub-section renders
              for all printers regardless of chamber capability. */}
          <div className="pt-2 mt-1 border-t border-bambu-dark-tertiary/60">
            <div className="flex items-center gap-2 mb-1.5">
              <Flame className="w-3.5 h-3.5 text-amber-600 dark:text-amber-400" />
              <span className="text-sm text-white">{t('settings.preheatTitle')}</span>
            </div>
            <p className="text-xs text-bambu-gray mb-2">
              {t('settings.preheatPerItemDesc')}
            </p>
            <div className="flex gap-1.5 mb-2">
              {(['inherit', 'on', 'off'] as PreheatOverride[]).map((opt) => (
                <button
                  key={opt}
                  type="button"
                  onClick={() => handlePreheatOverride(opt)}
                  className={`flex-1 px-2 py-1.5 text-xs rounded transition-colors ${
                    options.preheat_override === opt
                      ? 'bg-bambu-green text-white'
                      : 'bg-bambu-dark-tertiary text-bambu-gray hover:text-white'
                  }`}
                >
                  {t(`settings.preheatOverride_${opt}`)}
                </button>
              ))}
            </div>
            {options.preheat_override !== 'off' && supportedOptions?.preheat_chamber_target_override !== false && (
              <>
                <div className="flex items-center gap-2">
                  <label className="text-xs text-bambu-gray flex-1">
                    {t('settings.preheatTargetOverride')}
                  </label>
                  <input
                    type="number"
                    min={0}
                    max={MAX_CHAMBER_TEMP_C}
                    step={1}
                    value={options.preheat_chamber_target_override ?? ''}
                    onChange={(e) => handlePreheatTarget(e.target.value)}
                    placeholder="–"
                    className="w-16 px-2 py-1 bg-bambu-dark-tertiary border border-bambu-dark-tertiary rounded text-white text-xs text-right focus:outline-none focus:border-bambu-green"
                  />
                </div>
                {/* A typed 0 and a derived 0 do different things (upstream
                    #3041): the first asks for a bed-only preheat and still runs
                    the soak, the second skips the stage. Nothing here said so. */}
                <p className="text-[11px] text-bambu-gray mt-1">{t('settings.preheatTargetOverrideHelp')}</p>
              </>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
