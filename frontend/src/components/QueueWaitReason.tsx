import { useTranslation } from 'react-i18next';
import { useAuth } from '../contexts/AuthContext';
import { queueWaitText, type WaitingItem } from '../utils/queueWait';
import { useStaggerState } from './Queue/staggerState';

/** Navigation only: the addressed panel rechecks rights and never starts a preview. */
export function QueueRuntimeLink({ printerId, className, compact = false }: { printerId?: number | null; className?: string; compact?: boolean }) {
  const { t } = useTranslation();
  const { hasAllPermissions } = useAuth();
  if (!hasAllPermissions('system:read', 'printers:read', 'queue:read_all', 'archives:read_all')) {
    return <span className={className} data-hint={t('queueCard.runtimeOperator')}>{compact ? '!' : t('queueCard.runtimeOperator')}</span>;
  }
  return <a className={`text-bambu-green hover:underline ${className ?? ''}`}
    href={`/system${printerId != null ? `?printer_id=${printerId}` : ''}#print-state`}
    data-hint={t('queueCard.runtimeCheck')} aria-label={t('queueCard.runtimeCheck')}
    onClick={event => event.stopPropagation()}>{compact ? '↗' : t('queueCard.runtimeCheck')}</a>;
}

/** Who heats and who goes first, from the state the queue's banner reads. */
function StaggerWaitReason({ item }: { item: WaitingItem }) {
  const { t } = useTranslation();
  return <>{queueWaitText(item, t, useStaggerState())}</>;
}

export function QueueWaitReason({ item, printerId }: { item: WaitingItem; printerId?: number | null }) {
  const { t } = useTranslation();
  if (item.waiting_reason_code === 'stagger') return <StaggerWaitReason item={{ ...item, printer_id: item.printer_id ?? printerId }} />;
  const text = queueWaitText(item, t);
  return <>{text}{item.waiting_reason_code === 'dispatch_runtime_conflict'
    && <> <QueueRuntimeLink printerId={printerId ?? item.printer_id} /></>}</>;
}
