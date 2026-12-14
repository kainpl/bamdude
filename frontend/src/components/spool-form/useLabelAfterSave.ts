/**
 * «Print a label after saving» for a new spool of the built-in inventory (upstream #3612).
 *
 * Offered when device labels are on, the person may see label printers and queue labels,
 * and at least one printer is adopted. The choice and the printer are remembered in this
 * browser. Printing is the ordinary queue: one request for the created spools, no design
 * named, so the server takes the one that fits the printer's stock – a label that cannot be
 * queued only warns, the spools are saved.
 */
import { useEffect, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api, type LabelDevice } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { useToast } from '../../contexts/ToastContext';
import { LABEL_DEVICE_KEY, PRINT_LABEL_AFTER_SAVE_KEY } from './constants';

/** One request carries at most this many spools (``LabelJobCreate``). */
const SPOOLS_PER_REQUEST = 100;

function readRemembered(): { on: boolean; deviceId: number | null } {
  try {
    const device = Number(localStorage.getItem(LABEL_DEVICE_KEY));
    return {
      on: localStorage.getItem(PRINT_LABEL_AFTER_SAVE_KEY) === 'true',
      deviceId: Number.isInteger(device) && device > 0 ? device : null,
    };
  } catch {
    return { on: false, deviceId: null };
  }
}

function remember(key: string, value: string): void {
  try {
    localStorage.setItem(key, value);
  } catch {
    // A browser that keeps nothing still prints; it only forgets the choice.
  }
}

export interface LabelAfterSave {
  /** The row is offered at all. */
  available: boolean;
  on: boolean;
  setOn: (on: boolean) => void;
  devices: LabelDevice[];
  deviceId: number | null;
  setDeviceId: (id: number) => void;
  /** Queue one label per created spool; never throws, never blocks the save. */
  printFor: (spoolIds: number[]) => void;
}

export function useLabelAfterSave(active: boolean): LabelAfterSave {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const { showToast } = useToast();
  const [remembered] = useState(readRemembered);
  const [on, setOnState] = useState(remembered.on);
  const [chosen, setChosen] = useState<number | null>(remembered.deviceId);

  const allowed = active && hasPermission('label_devices:read') && hasPermission('label_jobs:create');
  const { data: preferences } = useQuery({
    queryKey: ['ui-preferences'],
    queryFn: () => api.getUiPreferences(),
    enabled: allowed,
  });
  const labelsOn = Boolean(preferences?.device_labels_enabled);
  const { data: allDevices } = useQuery({
    queryKey: ['label-devices'],
    queryFn: api.getLabelDevices,
    enabled: allowed && labelsOn,
  });
  const devices = (allDevices ?? []).filter((device) => device.enabled);
  const deviceId = devices.some((device) => device.id === chosen) ? chosen : (devices[0]?.id ?? null);
  const available = allowed && labelsOn && devices.length > 0;

  // A remembered printer that is gone falls back to the first one, silently.
  useEffect(() => {
    if (deviceId !== null && deviceId !== chosen) setChosen(deviceId);
  }, [deviceId, chosen]);

  const setOn = (next: boolean) => {
    setOnState(next);
    remember(PRINT_LABEL_AFTER_SAVE_KEY, String(next));
  };
  const setDeviceId = (id: number) => {
    setChosen(id);
    remember(LABEL_DEVICE_KEY, String(id));
  };

  const printFor = (spoolIds: number[]) => {
    if (!available || !on || deviceId === null || spoolIds.length === 0) return;
    const batches: number[][] = [];
    for (let i = 0; i < spoolIds.length; i += SPOOLS_PER_REQUEST) {
      batches.push(spoolIds.slice(i, i + SPOOLS_PER_REQUEST));
    }
    void (async () => {
      let queued = 0;
      try {
        for (const batch of batches) {
          const jobs = await api.createLabelJobs({ device_id: deviceId, spools: batch.map((id) => ({ id })) });
          queued += jobs.length;
        }
        showToast(t('inventory.labels.queuedOnDevice', { count: queued }), 'success');
      } catch (err) {
        const reason = err instanceof Error ? err.message : String(err);
        showToast(t('inventory.labels.notQueuedAfterSave', { reason }), 'warning');
      }
    })();
  };

  return { available, on, setOn, devices, deviceId, setDeviceId, printFor };
}
