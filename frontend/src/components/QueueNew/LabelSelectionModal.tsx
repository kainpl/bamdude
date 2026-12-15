import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Tag } from 'lucide-react';
import { Button } from '../Button';
import { Modal } from '../Modal';

/**
 * The selection's Label (G02 N08, upstream #3847): one text for every selected job, or none.
 * Remove clears the label of each; Set writes the trimmed text, which the server limits to 100.
 */
export function LabelSelectionModal({ count, busy, onApply, onClose }: {
  count: number;
  busy: boolean;
  onApply: (label: string | null) => void;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const [text, setText] = useState('');
  const label = text.trim();
  return (
    <Modal onClose={onClose} size="sm" closeDisabled={busy}
      title={t('queueNew.selection.labelTitle', { count })}
      icon={<Tag className="h-5 w-5 text-bambu-green" />}
      footer={<>
        <Button variant="secondary" disabled={busy} onClick={() => onApply(null)} data-testid="queue-label-clear">
          {t('queueNew.selection.labelClear')}
        </Button>
        <Button disabled={busy || !label} onClick={() => onApply(label)} data-testid="queue-label-set">
          {t('queueNew.selection.labelSet')}
        </Button>
      </>}>
      <div className="p-4">
        <label htmlFor="queueSelectionLabel" className="mb-1 block text-sm text-bambu-gray">{t('printModal.label')}</label>
        <input id="queueSelectionLabel" type="text" maxLength={100} value={text} autoFocus
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Enter' && label && !busy) onApply(label); }}
          placeholder={t('printModal.labelPlaceholder')}
          className="w-full rounded-lg border border-bambu-dark-tertiary bg-bambu-dark px-3 py-2 text-white focus:border-bambu-green focus:outline-none" />
      </div>
    </Modal>
  );
}
