import { useTranslation } from 'react-i18next';
import { RefreshCw } from 'lucide-react';

import { Button } from './Button';

/** Why a read failed, and the way on: asking again. */
export function FailureNote({ text, onRetry }: { text: string; onRetry: () => void }) {
  const { t } = useTranslation();
  return (
    <div role="alert" className="flex flex-wrap items-center gap-3 text-sm">
      <p className="text-red-400">{text}</p>
      <Button size="sm" variant="secondary" onClick={onRetry}>
        <RefreshCw className="w-3.5 h-3.5 mr-1" />
        {t('common.retry')}
      </Button>
    </div>
  );
}
