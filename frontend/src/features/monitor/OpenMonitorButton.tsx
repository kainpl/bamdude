import { useState } from 'react';
import { MonitorUp } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { Button } from '../../components/Button';
import { monitorUrl } from './location';
import type { MonitorView } from './types';

/** `compact`: on a phone only the icon shows, in a header row that has no room for the label. */
export function OpenMonitorButton({ view, sort, onOpened, compact = false }: { view: MonitorView; sort?: string; onOpened?: () => void; compact?: boolean }) {
  const { t } = useTranslation();
  const [blocked, setBlocked] = useState(false);
  const url = monitorUrl(view, sort);
  const open = () => {
    const child = window.open(url, '_blank', 'popup,width=1600,height=1000');
    if (child) {
      child.opener = null;
      onOpened?.();
    }
    else setBlocked(true);
  };
  return <div className="flex items-center gap-2">
    <Button size="sm" variant="outline" onClick={open} aria-label={compact ? t('monitor.open') : undefined} data-hint={compact ? t('monitor.open') : undefined}>
      <MonitorUp size={16} />{compact ? <span className="hidden sm:inline">{t('monitor.open')}</span> : t('monitor.open')}
    </Button>
    {blocked && <a href={url} target="_blank" rel="noopener noreferrer" className="text-sm text-bambu-green underline">{t('monitor.popupFallback')}</a>}
  </div>;
}
