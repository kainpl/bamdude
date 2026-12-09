import { useTranslation } from 'react-i18next';

/** The spare-parts catalog («Extended maintenance»); the route opens it only while the farm keeps the journal. */
export function SparePartsPage() {
  const { t } = useTranslation();
  return (
    <div className="p-4 space-y-4">
      <h1 className="text-2xl font-bold text-white">{t('nav.spareParts')}</h1>
    </div>
  );
}
