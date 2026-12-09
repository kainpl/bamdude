import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Info, Layers } from 'lucide-react';
import { api } from '../api/client';
import { useSlotSpoolNames, useSlotSpoolSwatches } from '../hooks/useSlotSpoolNames';
import { getGlobalTrayId, trayForSlot } from '../utils/amsHelpers';
import { getSwatchStyle } from '../utils/colors';

interface ConfigureSlotNoticeProps {
  printerId: number;
  amsId: number;
  trayId: number;
  /** The colour the dialog will send, six hex digits. */
  pickedHex: string;
  onUseSpoolColor: (hex: string) => void;
}

const hex6 = (value: string | null | undefined) => (value ?? '').replace('#', '').slice(0, 6).toUpperCase();

/**
 * What configuring this slot by hand does to what is already there: the spool
 * assigned to it, and AMS backup compatibility when the slot is masked by it.
 *
 * The spool stays assigned (the backend keeps the assignment once the printer
 * shows the write, `services/slot_person_write`); the person is told so, and
 * what a masked slot loses, before they press Configure.
 */
export function ConfigureSlotNotice({ printerId, amsId, trayId, pickedHex, onUseSpoolColor }: ConfigureSlotNoticeProps) {
  const { t } = useTranslation();
  const globalId = getGlobalTrayId(amsId, trayId, amsId === 255);
  const spoolName = useSlotSpoolNames(printerId).get(globalId);
  const spoolHex = hex6(useSlotSpoolSwatches(printerId).get(globalId)?.rgba);
  const { data: printer } = useQuery({
    queryKey: ['printer', printerId],
    queryFn: () => api.getPrinter(printerId),
  });
  const { data: status } = useQuery({
    queryKey: ['printerStatus', printerId],
    queryFn: () => api.getPrinterStatus(printerId),
  });

  if (!spoolName) return null;

  const unit = status?.ams?.find(u => u.id === amsId);
  const masked = !!(unit && trayForSlot(unit.tray, trayId)?.actual);
  const policy = printer?.ams_policies?.backup_compatibility;
  const tellsGeneric = !!policy?.generic_base_material;
  const tellsColor = !!policy?.normalize_color;
  const canonicalHex = hex6(policy?.canonical_color_rgba);
  const picked = hex6(pickedHex);
  const colorDiffers = !!spoolHex && !!picked && picked !== spoolHex;
  const what = tellsGeneric && tellsColor ? 'whatBoth' : tellsGeneric ? 'whatGeneric' : 'whatColor';

  return (
    <div className="space-y-3" data-testid="configure-slot-notice">
      <div role="note" className="p-3 rounded-lg border border-bambu-dark-tertiary bg-bambu-dark text-sm space-y-1.5">
        <p className="flex items-center gap-2 font-medium text-white">
          <Info className="w-4 h-4 text-bambu-blue shrink-0" aria-hidden="true" />
          {t('configureAmsSlot.assignedSpool.title', { name: spoolName })}
        </p>
        <p className="text-bambu-gray-light">{t('configureAmsSlot.assignedSpool.keeps')}</p>
        <p className="text-bambu-gray-light">{t('configureAmsSlot.assignedSpool.otherSpool')}</p>
        {colorDiffers && (
          <div className="flex flex-wrap items-center gap-2 pt-1">
            <span className="text-amber-700 dark:text-amber-400">
              {t('configureAmsSlot.assignedSpool.colorDiffers', { picked: `#${picked}`, spool: `#${spoolHex}` })}
            </span>
            <button
              type="button"
              onClick={() => onUseSpoolColor(spoolHex)}
              className="inline-flex items-center gap-1.5 h-7 px-2 rounded-md border border-white/20 hover:border-white/40 text-xs text-white"
            >
              <span className="w-3.5 h-3.5 rounded-full border border-black/20" style={getSwatchStyle(spoolHex)} />
              {t('configureAmsSlot.assignedSpool.useSpoolColor')}
            </button>
          </div>
        )}
      </div>

      {masked && policy && (tellsGeneric || tellsColor) && (
        <div
          role="note"
          className="p-3 rounded-lg border border-amber-500/40 bg-amber-500/10 text-sm space-y-1.5"
        >
          <p className="flex items-center gap-2 font-medium text-amber-700 dark:text-amber-300">
            <Layers className="w-4 h-4 shrink-0" aria-hidden="true" />
            {t('configureAmsSlot.backupMode.title')}
          </p>
          <p className="text-bambu-gray-light">{t(`configureAmsSlot.backupMode.${what}`)}</p>
          {tellsColor && canonicalHex && (
            <p className="flex items-center gap-2 text-bambu-gray-light">
              {t('configureAmsSlot.backupMode.sharedColor')}
              <span className="w-3.5 h-3.5 rounded-full border border-black/20" style={getSwatchStyle(canonicalHex)} />
              <span className="font-mono text-xs">#{canonicalHex}</span>
            </p>
          )}
          <p className="text-bambu-gray-light">{t('configureAmsSlot.backupMode.consequence')}</p>
          <p className="text-bambu-gray-light">{t('configureAmsSlot.backupMode.back')}</p>
          <p className="text-bambu-gray-light">{t('configureAmsSlot.backupMode.off')}</p>
        </div>
      )}
    </div>
  );
}
