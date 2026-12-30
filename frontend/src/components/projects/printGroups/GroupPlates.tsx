import { useTranslation } from 'react-i18next';
import { Link } from 'react-router';

import type { PrintGroup, PrintGroupPlate } from '../../../api/client';
import { unslicedPlates } from './groupRows';

/** They come newest first, sliced ones before the rest: these are what is printed from. */
const NAMED = 3;

/** What makes the group's parts already, and what of it is not as it was asked; and what cannot, being of another material. */
export function GroupPlates({ group }: { group: PrintGroup }) {
  const { t } = useTranslation();
  const waiting = new Set<PrintGroupPlate>(unslicedPlates(group));
  // A project whose every part is sliced waits for nothing. What a hidden one holds is not told.
  const said = group.plates.filter((plate) => plate.state === 'sliced' || waiting.has(plate) || (plate.hidden && group.state === 'assembled'));
  const differs = ({ layer, materials, outdated }: PrintGroupPlate) =>
    [
      layer !== null && t('prepare.plate.layer', { value: layer }),
      materials.length > 0 && t('prepare.plate.material', { materials: materials.join(', ') }),
      outdated && t('prepare.plate.outdated'),
    ].filter(Boolean).join(', ');
  const refused = group.parts.filter((part) => part.wrong_material.length > 0);
  return (
    <ul className="space-y-0.5 text-xs text-bambu-gray break-words empty:hidden">
      {said.slice(0, NAMED).map((plate, index) => {
        const difference = differs(plate);
        return (
          <li key={plate.library_file_id ?? `hidden-${index}`}>
            {t(`prepare.plate.${plate.state}`)}:{' '}
            {plate.library_file_id !== null ? (
              <Link to={`/files?selected=${plate.library_file_id}`} className="text-white hover:text-bambu-green hover:underline">{plate.name}</Link>
            ) : (
              t('prepare.plate.hidden')
            )}
            {difference && <span className="text-amber-700 dark:text-amber-400"> – {difference}</span>}
          </li>
        );
      })}
      {said.length > NAMED && <li>{t('prepare.plate.more', { count: said.length - NAMED })}</li>}
      {refused.map((part) => (
        <li key={`part-${part.part_id}`} className="text-amber-700 dark:text-amber-400">
          {t('prepare.wrongMaterial', { part: part.name, materials: part.wrong_material.join(', ') })}
        </li>
      ))}
    </ul>
  );
}
