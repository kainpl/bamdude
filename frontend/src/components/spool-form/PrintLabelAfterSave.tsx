/** The «Print a label after saving» row of the new-spool form (upstream #3612); state in ``useLabelAfterSave``. */
import { useTranslation } from 'react-i18next';
import { Printer } from 'lucide-react';
import { Select } from '../Select';
import type { LabelAfterSave } from './useLabelAfterSave';

export function PrintLabelAfterSaveRow({ state }: { state: LabelAfterSave }) {
  const { t } = useTranslation();
  if (!state.available) return null;
  return (
    <div className="flex flex-wrap items-center gap-3 px-4 py-2 border-b border-bambu-dark-tertiary flex-shrink-0">
      <label className="flex items-center gap-2 cursor-pointer">
        <input
          type="checkbox"
          data-testid="print-label-after-save"
          checked={state.on}
          onChange={(e) => state.setOn(e.target.checked)}
          className="accent-bambu-green w-4 h-4"
        />
        <Printer className="w-4 h-4 text-bambu-gray" />
        <span className="text-sm text-white">{t('inventory.labels.printAfterSave')}</span>
      </label>
      {state.on && state.devices.length > 1 && (
        <Select
          size="sm"
          aria-label={t('inventory.labels.printAfterSaveDevice')}
          value={state.deviceId ?? ''}
          onChange={(e) => state.setDeviceId(Number(e.target.value))}
          className="min-w-0 max-w-xs"
        >
          {state.devices.map((device) => (
            <option key={device.id} value={device.id}>
              {device.name || device.model || device.installation_id}
            </option>
          ))}
        </Select>
      )}
    </div>
  );
}
