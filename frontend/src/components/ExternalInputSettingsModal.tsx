import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useQueryClient } from '@tanstack/react-query';
import { Loader2, Pencil } from 'lucide-react';
import { api, ApiError, type ExternalInputSettings } from '../api/client';
import { externalInputsQueryKey, safeExternalLink } from '../utils/externalInput';
import { externalSlotIndex } from '../utils/trayIds';
import { Button } from './Button';
import { Modal } from './Modal';

export const EXTERNAL_INPUT_NAME_MAX = 50;
export const EXTERNAL_INPUT_LINK_MAX = 500;

interface ExternalInputSettingsModalProps {
  printerId: number;
  /** The printer's external inputs: global tray id and the label it has without a name. */
  inputs: { trayId: number; defaultLabel: string }[];
  settings: ExternalInputSettings | undefined;
  onClose: () => void;
}

type Draft = Record<number, { name: string; link: string }>;

const INPUT = 'w-full px-3 py-2 bg-bambu-dark border rounded-lg text-white text-sm placeholder-bambu-gray/50 focus:outline-none';

/**
 * Name and link of each external spool input of a printer (upstream #3874).
 *
 * The name replaces "External" / Ext-L / Ext-R / Ext-n; the link adds an "Open <name>" item
 * to the slot's hover card. Only http(s) links a browser opens as written are accepted.
 */
export function ExternalInputSettingsModal({ printerId, inputs, settings, onClose }: ExternalInputSettingsModalProps) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const stored = (trayId: number) => settings?.[externalSlotIndex(trayId)];
  const [draft, setDraft] = useState<Draft>(() =>
    Object.fromEntries(inputs.map(({ trayId }) => [trayId, { name: stored(trayId)?.name ?? '', link: stored(trayId)?.link ?? '' }])),
  );
  const [saving, setSaving] = useState(false);
  // 'link': the server refused a link (422); 'other': permission, network, server.
  const [error, setError] = useState<'link' | 'other' | null>(null);

  const linkInvalid = (trayId: number) => {
    const link = draft[trayId]?.link.trim() ?? '';
    return link !== '' && safeExternalLink(link) === null;
  };
  const anyInvalid = inputs.some(({ trayId }) => linkInvalid(trayId));

  const save = async () => {
    if (anyInvalid) return;
    setSaving(true);
    setError(null);
    let saved = 0;
    try {
      for (const { trayId } of inputs) {
        const name = draft[trayId].name.trim();
        const link = draft[trayId].link.trim();
        const before = stored(trayId);
        if (name === (before?.name ?? '') && link === (before?.link ?? '')) continue;
        await api.saveExternalInput(printerId, externalSlotIndex(trayId), { name: name || null, link: link || null });
        saved += 1;
      }
      onClose();
    } catch (err) {
      // Only blame the links when the server refused one; the rest is said in the person's language.
      setError(err instanceof ApiError && err.status === 422 ? 'link' : 'other');
    } finally {
      // Also after a failure part-way through several inputs: the card shows what was saved.
      if (saved > 0) await queryClient.invalidateQueries({ queryKey: externalInputsQueryKey(printerId) });
      setSaving(false);
    }
  };

  return (
    <Modal
      onClose={onClose}
      closeDisabled={saving}
      size="md"
      title={t('printers.externalInputSettings.title')}
      icon={<Pencil className="w-5 h-5 text-bambu-green" />}
      alert={error ? (
        <p className="px-4 text-sm text-red-400" role="alert">
          {t(error === 'link' ? 'printers.externalInputSettings.saveRefused' : 'printers.externalInputSettings.saveError')}
        </p>
      ) : undefined}
      footer={
        <div className="flex gap-3">
          <Button variant="secondary" onClick={onClose} className="flex-1" disabled={saving}>
            {t('common.cancel')}
          </Button>
          <Button onClick={save} className="flex-1" disabled={saving || anyInvalid} data-testid="external-input-settings-save">
            {saving ? <Loader2 className="w-4 h-4 mr-2 animate-spin" /> : null}
            {t('common.save')}
          </Button>
        </div>
      }
    >
      <div className="p-4 space-y-4">
        <p className="text-sm text-bambu-gray">{t('printers.externalInputSettings.description')}</p>
        {inputs.map(({ trayId, defaultLabel }) => (
          <fieldset key={trayId} className="space-y-2" data-testid={`external-input-settings-${externalSlotIndex(trayId)}`}>
            {inputs.length > 1 && <legend className="text-xs font-medium text-white mb-1">{defaultLabel}</legend>}
            <label className="block">
              <span className="block text-xs text-bambu-gray mb-1">{t('printers.externalInputSettings.name')}</span>
              <input
                type="text"
                value={draft[trayId].name}
                maxLength={EXTERNAL_INPUT_NAME_MAX}
                placeholder={defaultLabel}
                onChange={(e) => setDraft((d) => ({ ...d, [trayId]: { ...d[trayId], name: e.target.value } }))}
                className={`${INPUT} border-bambu-dark-tertiary focus:border-bambu-green`}
              />
            </label>
            <label className="block">
              <span className="block text-xs text-bambu-gray mb-1">{t('printers.externalInputSettings.link')}</span>
              <input
                type="url"
                inputMode="url"
                value={draft[trayId].link}
                maxLength={EXTERNAL_INPUT_LINK_MAX}
                placeholder={t('printers.externalInputSettings.linkPlaceholder')}
                aria-invalid={linkInvalid(trayId)}
                onChange={(e) => setDraft((d) => ({ ...d, [trayId]: { ...d[trayId], link: e.target.value } }))}
                className={`${INPUT} ${linkInvalid(trayId) ? 'border-red-500' : 'border-bambu-dark-tertiary focus:border-bambu-green'}`}
              />
              {linkInvalid(trayId) && (
                <span className="block text-xs text-red-400 mt-1">{t('printers.externalInputSettings.linkInvalid')}</span>
              )}
            </label>
          </fieldset>
        ))}
      </div>
    </Modal>
  );
}
