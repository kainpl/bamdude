import { useTranslation } from 'react-i18next';
import type { QueueRowFilament } from '../../api/client';
import { getColorName } from '../../utils/colors';
import { displayHex } from '../../utils/displayHex';

function filamentLabel(type: string | null | undefined, color: string | null | undefined) {
  const hex = displayHex(color);
  const kind = (type ?? '').trim();
  return { hex, label: [kind, hex ? getColorName(hex, kind) : ''].filter(Boolean).join(' · ') };
}

function Dot({ hex }: { hex: string }) {
  return <span className="h-2.5 w-2.5 shrink-0 rounded-full border border-bambu-gray/60" style={{ backgroundColor: hex }} data-hint={hex} />;
}

/**
 * One filament of a queue row's plate: «PLA · Bone White» (#3742), and for a mapped
 * slot the tray it takes – «PETG · Cyan → PETG · Asphalt (A2)» – amber when that
 * tray holds a material the file's cannot be printed with, or the printer reports no
 * filament there. A pinned tray that ran empty shows the AMS Backup twin it feeds from.
 */
export function RowFilament({ filament }: { filament: QueueRowFilament }) {
  const { t } = useTranslation();
  const file = filamentLabel(filament.type, filament.color);
  const tray = filament.tray;
  if (!file.label) return null;
  let trayPart = null;
  if (tray) {
    const held = filamentLabel(tray.type, tray.color);
    const warn = tray.mismatch || tray.empty;
    const hint = tray.empty
      ? t('queueNew.trayEmptyHint', { tray: tray.label })
      : tray.mismatch
        ? t('queueNew.trayMismatchHint', { tray: tray.label, held: tray.type ?? '', wanted: tray.wanted ?? filament.type ?? '' })
        : tray.backup_for
          ? t('queueNew.trayBackupHint', { tray: tray.label, pin: tray.backup_for })
          : t('queueNew.trayHint', { tray: tray.label });
    const text = tray.empty
      ? t('queueNew.trayEmpty', { tray: tray.label })
      : held.label
        ? `${held.label} (${tray.label})`
        : tray.label;
    trayPart = (
      <>
        <span aria-hidden="true">→</span>
        <span className={`inline-flex items-center gap-1 ${warn ? 'font-medium text-amber-600 dark:text-amber-400' : ''}`} data-hint={hint}>
          {!tray.empty && held.hex && <Dot hex={held.hex} />}
          <span>{text}</span>
        </span>
      </>
    );
  }
  return (
    <span className="inline-flex items-center gap-1 whitespace-nowrap">
      {file.hex && <Dot hex={file.hex} />}
      <span>{file.label}</span>
      {trayPart}
    </span>
  );
}
