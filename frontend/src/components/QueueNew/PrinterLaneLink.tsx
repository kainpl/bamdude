import { Link } from 'react-router';
import { Printer } from 'lucide-react';
import { useTranslation } from 'react-i18next';

/**
 * A list row's printer: its name, linking to the printer's card on the Printers page — as the
 * printer section's header does in «By printer». A row whose printer is not known shows the name
 * alone.
 */
export function PrinterLaneLink({ printerId, name }: { printerId: number | null | undefined; name: string }) {
  const { t } = useTranslation();
  const label = (
    <>
      <Printer className="h-3 w-3" />
      {name}
    </>
  );
  if (printerId == null) return <span className="inline-flex items-center gap-1 text-bambu-gray-light">{label}</span>;
  return (
    <Link to={`/#printer-${printerId}`} data-hint={t('queueCard.goToPrinter')} data-testid="queue-row-printer-link"
      // The row around it selects and drags; following the link does neither.
      onClick={(event) => event.stopPropagation()} onPointerDown={(event) => event.stopPropagation()}
      className="inline-flex items-center gap-1 text-bambu-gray-light hover:text-bambu-green hover:underline">
      {label}
    </Link>
  );
}
