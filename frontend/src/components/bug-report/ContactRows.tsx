import { useId } from 'react';
import { Plus, X } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import type { Contact, ContactChannel } from '../../api/client';
import { Select } from '../Select';
import { MAX_CONTACTS, contactInvalid, emptyContact } from './reportFields';

const VALUE_MAX = 200;
const CHANNELS: readonly ContactChannel[] = ['telegram', 'whatsapp', 'signal', 'phone', 'email', 'other'];

interface ContactRowsProps {
  value: Contact[];
  onChange: (next: Contact[]) => void;
}

export function ContactRows({ value, onChange }: ContactRowsProps) {
  const { t } = useTranslation();
  const legendId = useId();

  const update = (index: number, patch: Partial<Contact>) =>
    onChange(value.map((c, i) => (i === index ? { ...c, ...patch } : c)));

  return (
    <fieldset aria-labelledby={legendId} className="space-y-2 rounded-lg border border-bambu-dark-tertiary p-3">
      <legend id={legendId} className="px-1 text-sm text-bambu-gray">
        {t('bugReport.contacts.title')}
      </legend>
      {value.map((contact, index) => (
        <div key={index}>
          <div className="flex gap-2">
            <Select
              aria-label={t('bugReport.contacts.channel')}
              className="w-32 min-w-0 flex-shrink-0"
              value={contact.channel}
              onChange={(e) => update(index, { channel: e.target.value as ContactChannel })}
            >
              {CHANNELS.map((channel) => (
                <option key={channel} value={channel}>
                  {t(`bugReport.contacts.channels.${channel}`)}
                </option>
              ))}
            </Select>
            <input
              type={contact.channel === 'email' ? 'email' : 'text'}
              aria-label={t('bugReport.contacts.value')}
              aria-invalid={contactInvalid(contact) || undefined}
              placeholder={t(`bugReport.contacts.placeholders.${contact.channel}`)}
              maxLength={VALUE_MAX}
              value={contact.value}
              onChange={(e) => update(index, { value: e.target.value })}
              className="flex-1 min-w-0 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white placeholder-bambu-gray-dark focus:border-bambu-green focus:outline-none"
            />
            <button
              type="button"
              aria-label={t('bugReport.contacts.remove')}
              data-hint={t('bugReport.contacts.remove')}
              onClick={() => onChange(value.filter((_, i) => i !== index))}
              className="px-2 text-bambu-gray hover:text-white"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
          {contactInvalid(contact) && (
            <p className="mt-1 text-xs text-status-error">{t('bugReport.contacts.invalidEmail')}</p>
          )}
        </div>
      ))}
      {value.length < MAX_CONTACTS && (
        <button
          type="button"
          onClick={() => onChange([...value, emptyContact()])}
          className="flex items-center gap-1 text-xs text-bambu-green hover:text-bambu-green-light"
        >
          <Plus className="w-3.5 h-3.5" />
          {t('bugReport.contacts.add')}
        </button>
      )}
      <p className="text-xs text-bambu-gray-dark">{t('bugReport.contacts.privacy')}</p>
    </fieldset>
  );
}
