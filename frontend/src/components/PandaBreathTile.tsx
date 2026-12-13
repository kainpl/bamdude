import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { Power } from 'lucide-react';
import { api, type ApiError, type PandaBreathCommand, type PandaBreathMode, type PandaBreathState } from '../api/client';
import { useToast } from '../contexts/ToastContext';
import { PANDA_BREATH_MAX_TARGET_C } from '../utils/printer';
import { HeaterThermometer } from './HeaterThermometer';
import { Modal } from './Modal';

/**
 * BIQU Panda Breath bound to the printer (upstream Bambuddy #1466): a tile with
 * its chamber reading beside the printer's own temperatures, and a window to
 * switch it, pick its mode and set its target.
 *
 * Upstream opens a popover on the tile; the printer card here controls through
 * windows (temperatures, motion), so the heater gets one too.
 *
 * It answers on the MQTT broker without the printer, so only the control right
 * and the device being online gate the window, never the printer's connection.
 * The backend finds the device by the printer's serial number: the window sends
 * nothing that names the device.
 */

const MODES: PandaBreathMode[] = ['auto mode', 'power on', 'filament drying'];

function useModeLabels(): Record<PandaBreathMode, string> {
  const { t } = useTranslation();
  return {
    'auto mode': t('printers.pandaBreath.modeAuto'),
    'power on': t('printers.pandaBreath.modeOn'),
    'filament drying': t('printers.pandaBreath.modeDrying'),
  };
}

function isMode(value: string | null): value is PandaBreathMode {
  return value !== null && (MODES as string[]).includes(value);
}

export function PandaBreathTile({
  printerId,
  panda,
  canControl,
}: {
  printerId: number;
  panda: PandaBreathState;
  canControl: boolean;
}) {
  const { t } = useTranslation();
  const modeLabels = useModeLabels();
  const [open, setOpen] = useState(false);
  const offline = panda.online === false;
  const usable = canControl && !offline;

  const modeLabel = isMode(panda.mode) ? modeLabels[panda.mode] : panda.mode;
  const drying = panda.drying_running && panda.drying_remaining_min != null
    ? t('printers.pandaBreath.dryingLeft', { minutes: Math.round(panda.drying_remaining_min) })
    : null;
  const hint = offline
    ? t('printers.pandaBreath.offline')
    : !canControl
      ? t('printers.permission.noControl')
      : [modeLabel, drying].filter(Boolean).join(' · ') || undefined;

  const reading = offline ? (
    t('printers.pandaBreath.offline')
  ) : (
    <>
      {panda.chamber_temp != null ? `${Math.round(panda.chamber_temp)}°C` : '–'}
      {panda.work_on && panda.target_temp != null ? ` / ${Math.round(panda.target_temp)}°` : ''}
    </>
  );
  const body = (
    <>
      <HeaterThermometer
        className="w-[var(--pc-i35,0.875rem)] h-[var(--pc-i35,0.875rem)] mb-0.5"
        color="text-green-400"
        isHeating={panda.work_on === true}
      />
      <p className="text-[length:var(--pc-t9,9px)] text-bambu-gray">{t('printers.pandaBreath.name')}</p>
      <p className="text-[length:var(--pc-t11,11px)] text-white">{reading}</p>
    </>
  );

  return (
    <>
      {usable ? (
        <button
          type="button"
          onClick={() => setOpen(true)}
          className="text-center px-2 py-1.5 bg-bambu-dark rounded-lg flex-1 flex flex-col justify-center items-center transition-colors hover:bg-bambu-dark-tertiary"
          data-hint={hint}
          aria-label={t('printers.pandaBreath.name')}
          data-testid="panda-breath-tile"
        >
          {body}
        </button>
      ) : (
        <div
          className="text-center px-2 py-1.5 bg-bambu-dark rounded-lg flex-1 flex flex-col justify-center items-center opacity-80"
          data-hint={hint}
          data-testid="panda-breath-tile"
        >
          {body}
        </div>
      )}
      {open && <PandaBreathModal printerId={printerId} panda={panda} onClose={() => setOpen(false)} />}
    </>
  );
}

function PandaBreathModal({
  printerId,
  panda,
  onClose,
}: {
  printerId: number;
  panda: PandaBreathState;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const { showToast } = useToast();
  const queryClient = useQueryClient();
  const modeLabels = useModeLabels();
  const [error, setError] = useState<string | null>(null);
  // What the person is typing; absent means "show the device's target".
  const [draft, setDraft] = useState<string | null>(null);

  const mutation = useMutation({
    mutationFn: (command: PandaBreathCommand) => api.sendPandaBreathCommand(printerId, command),
    onSuccess: () => {
      setError(null);
      queryClient.invalidateQueries({ queryKey: ['printerStatus', printerId] });
      showToast(t('printers.pandaBreath.sent'), 'success');
      onClose();
    },
    onError: (e: ApiError) => setError(e.message),
  });

  const offline = panda.online === false;
  const disabled = offline || mutation.isPending;
  const shown = draft ?? (panda.target_temp != null ? String(Math.round(panda.target_temp)) : '');
  const typed = Number(shown);
  const targetValid = shown.trim() !== '' && Number.isInteger(typed) && typed >= 0 && typed <= PANDA_BREATH_MAX_TARGET_C;
  const drying = panda.drying_running && panda.drying_remaining_min != null
    ? t('printers.pandaBreath.dryingLeft', { minutes: Math.round(panda.drying_remaining_min) })
    : null;

  return (
    <Modal onClose={onClose} title={t('printers.pandaBreath.name')} size="sm" closeDisabled={mutation.isPending}>
      <div className="p-4 space-y-3">
        <div className="flex items-center gap-2 px-2 py-2 rounded bg-bambu-dark">
          <HeaterThermometer className="w-4 h-4 shrink-0" color="text-green-400" isHeating={panda.work_on === true} />
          <span className="text-xs text-white flex-1 min-w-0 truncate">{t('printers.temperatures.chamber')}</span>
          <span className="text-[11px] text-bambu-gray tabular-nums shrink-0">
            {offline
              ? t('printers.pandaBreath.offline')
              : `${panda.chamber_temp != null ? Math.round(panda.chamber_temp) : '–'}°C${
                  panda.target_temp != null ? ` / ${Math.round(panda.target_temp)}°C` : ''
                }`}
          </span>
        </div>
        {drying && <p className="text-[11px] text-bambu-gray">{drying}</p>}

        <button
          type="button"
          disabled={disabled}
          onClick={() => mutation.mutate({ work_on: !panda.work_on })}
          className="h-8 w-full rounded-lg border border-bambu-dark-tertiary bg-bambu-dark px-2 text-xs font-medium text-white transition-colors hover:bg-bambu-dark-tertiary disabled:cursor-not-allowed disabled:opacity-50 flex items-center justify-center gap-1.5"
        >
          <Power className="w-3.5 h-3.5" />
          {panda.work_on ? t('printers.pandaBreath.turnOff') : t('printers.pandaBreath.turnOn')}
        </button>

        <div className="space-y-1.5">
          <p className="text-[11px] text-bambu-gray">{t('printers.pandaBreath.mode')}</p>
          <div className="grid grid-cols-3 gap-1.5">
            {MODES.map((mode) => (
              <button
                key={mode}
                type="button"
                disabled={disabled}
                aria-pressed={panda.mode === mode}
                onClick={() => mutation.mutate({ mode })}
                className={`h-8 rounded-lg border px-1 text-[11px] font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-50 ${
                  panda.mode === mode
                    ? 'border-bambu-green bg-bambu-green/20 text-white'
                    : 'border-bambu-dark-tertiary bg-bambu-dark text-white hover:bg-bambu-dark-tertiary'
                }`}
              >
                {modeLabels[mode]}
              </button>
            ))}
          </div>
        </div>

        <div className="space-y-1.5">
          <label htmlFor={`panda-breath-target-${printerId}`} className="block text-[11px] text-bambu-gray">
            {t('printers.pandaBreath.target', { max: PANDA_BREATH_MAX_TARGET_C })}
          </label>
          <div className="flex items-center gap-1.5">
            <input
              id={`panda-breath-target-${printerId}`}
              type="number"
              min={0}
              max={PANDA_BREATH_MAX_TARGET_C}
              step={1}
              value={shown}
              disabled={disabled}
              onChange={(e) => setDraft(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && targetValid) mutation.mutate({ target_temp: typed });
              }}
              className="w-20 px-1.5 py-1 rounded bg-bambu-dark-tertiary text-white text-[11px] text-center tabular-nums border border-transparent focus:border-bambu-green focus:outline-none disabled:opacity-50"
            />
            <button
              type="button"
              disabled={disabled || !targetValid}
              onClick={() => mutation.mutate({ target_temp: typed })}
              className="h-7 px-3 rounded-lg bg-bambu-green text-[11px] font-medium text-white transition-colors hover:bg-bambu-green/80 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {t('printers.pandaBreath.setTarget')}
            </button>
          </div>
        </div>

        {error && <p className="text-[11px] text-red-400 leading-relaxed">{error}</p>}
      </div>
    </Modal>
  );
}
