import { useTranslation } from 'react-i18next';

import type { LinePrintGroups, PrintGroup } from '../../../api/client';
import { useGroupWords } from './groupWords';

/** What is asked of a group's parts, once for them all; `materialSaid` – the line's own stands beside it already. */
export function GroupParams({ line, group, materialSaid = false }: { line: LinePrintGroups; group: PrintGroup; materialSaid?: boolean }) {
  const { t } = useTranslation();
  const words = useGroupWords();
  const facts = words.all(group, line, materialSaid);
  return <>{facts.length > 0 ? facts.join(' · ') : t('prepare.noParams')}</>;
}
