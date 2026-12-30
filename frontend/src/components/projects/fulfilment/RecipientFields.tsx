import { useEffect, useId, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api } from '../../../api/client';
import type { ContactPlan, FulfilmentRecipient, RecipientChoice } from '../../../api/client';
import { useAuth } from '../../../contexts/AuthContext';
import { useDeliveryMethods } from '../../../hooks/useDeliveryMethods';
import { Select } from '../../Select';

const FIELD_CLS = 'w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded text-white';
/** The snapshot columns of `stock_issues` — `String(255)` (final review M7). */
const MAX_LEN = 255;
/** How long typing settles before the server is asked — the search and the box's plan. */
const SETTLE_MS = 300;

/** ``value`` once it has stayed the same for ``delay`` — compared by content, so a fresh object
 * of the same fields each render does not restart the wait (final review). */
function useSettled<T>(value: T, delay = SETTLE_MS): T {
  const key = JSON.stringify(value);
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(JSON.parse(key) as T), delay);
    return () => clearTimeout(timer);
  }, [key, delay]);
  return settled;
}

/**
 * Who takes the goods (spec workshop-order-issue, rules 1 and 27): name, phone, a
 * delivery method off the directory and its details — copied into the issue as
 * text, so a later edit of the contact or the directory does not rewrite it. The
 * issue dialog and the stock page's manual issue both ask it this way.
 *
 * With a customer (spec issue-recipient-as-contact): «Pick from contacts» fills the
 * four fields from one of its contacts (`customers:read`), and a box keeps the
 * recipient as its contact — a new one, or the delivery of the same person — for
 * whoever may write the contacts (`customers:update`). What the box does is the
 * server's answer (`contact-plan`), never decided here.
 */
export function RecipientFields({
  value,
  onChange,
  customerId = null,
  keepable = true,
}: {
  value: FulfilmentRecipient;
  onChange: (next: FulfilmentRecipient) => void;
  customerId?: number | null;
  /** False – whoever this is, they are no contact of the customer's: the box is not offered. */
  keepable?: boolean;
}) {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const { data: methods = [] } = useDeliveryMethods();
  const names = methods.map((m) => m.name);
  // A snapshot may name a method since renamed or removed: it stays pickable.
  if (value.delivery_method && !names.includes(value.delivery_method)) names.unshift(value.delivery_method);
  const set = (field: 'name' | 'phone' | 'delivery_method' | 'delivery_details', text: string) => {
    const next: FulfilmentRecipient = { ...value, [field]: text || null };
    // Another name or phone is another person: the picked contact no longer speaks for it.
    if (field === 'name' || field === 'phone') next.contact_id = null;
    onChange(next);
  };
  const pick = (choice: RecipientChoice) =>
    onChange({
      ...value,
      name: choice.name,
      phone: choice.phone,
      delivery_method: choice.delivery_method,
      delivery_details: choice.delivery_details,
      contact_id: choice.id,
    });

  return (
    <>
      {customerId != null && hasPermission('customers:read') && (
        <ContactSearch customerId={customerId} onPick={pick} />
      )}
      <label className="text-sm space-y-1">
        <span className="text-bambu-gray">{t('orders.fulfil.recipientName')}</span>
        <input
          value={value.name ?? ''}
          onChange={(e) => set('name', e.target.value)}
          maxLength={MAX_LEN}
          aria-label={t('orders.fulfil.recipientName')}
          className={FIELD_CLS}
        />
      </label>
      <label className="text-sm space-y-1">
        <span className="text-bambu-gray">{t('orders.fulfil.phone')}</span>
        <input
          value={value.phone ?? ''}
          onChange={(e) => set('phone', e.target.value)}
          maxLength={MAX_LEN}
          aria-label={t('orders.fulfil.phone')}
          className={FIELD_CLS}
        />
      </label>
      <label className="text-sm space-y-1">
        <span className="text-bambu-gray">{t('orders.fulfil.deliveryMethod')}</span>
        <Select
          value={value.delivery_method ?? ''}
          onChange={(e) => set('delivery_method', e.target.value)}
          aria-label={t('orders.fulfil.deliveryMethod')}
          className="w-full"
        >
          <option value="">{t('orders.fulfil.noMethod')}</option>
          {names.map((name) => (
            <option key={name} value={name}>
              {name}
            </option>
          ))}
        </Select>
      </label>
      <label className="text-sm space-y-1">
        <span className="text-bambu-gray">{t('orders.fulfil.deliveryDetails')}</span>
        <input
          value={value.delivery_details ?? ''}
          onChange={(e) => set('delivery_details', e.target.value)}
          maxLength={MAX_LEN}
          aria-label={t('orders.fulfil.deliveryDetails')}
          className={FIELD_CLS}
        />
      </label>
      {keepable && customerId != null && hasPermission('customers:update') && (
        <KeepAsContact customerId={customerId} value={value} onChange={onChange} />
      )}
    </>
  );
}

function ContactSearch({ customerId, onPick }: { customerId: number; onPick: (choice: RecipientChoice) => void }) {
  const { t } = useTranslation();
  const inputId = useId();
  const [query, setQuery] = useState('');
  const settled = useSettled(query.trim());
  const found = useQuery({
    queryKey: ['customer-recipients', customerId, settled],
    queryFn: () => api.searchCustomerRecipients(customerId, settled),
    enabled: settled !== '',
    retry: false,
  });
  return (
    <div className="col-span-full space-y-1 text-sm">
      <label htmlFor={inputId} className="text-bambu-gray">
        {t('orders.fulfil.pickContact')}
      </label>
      <input
        id={inputId}
        type="search"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        maxLength={MAX_LEN}
        placeholder={t('orders.fulfil.pickContactPlaceholder')}
        className={FIELD_CLS}
      />
      {query.trim() !== '' && found.data && (
        <ul className="max-h-48 overflow-y-auto rounded border border-bambu-dark-tertiary">
          {found.data.length === 0 ? (
            <li className="px-3 py-2 text-bambu-gray">{t('orders.fulfil.noContactsFound')}</li>
          ) : (
            found.data.map((choice) => (
              <li key={choice.id}>
                <button
                  type="button"
                  onClick={() => {
                    onPick(choice);
                    setQuery('');
                  }}
                  className="w-full px-3 py-2 text-left hover:bg-bambu-dark-tertiary"
                >
                  <span className="text-white">{choice.name ?? '–'}</span>
                  {choice.phone && <span className="ml-2 text-bambu-gray">{choice.phone}</span>}
                  {(choice.delivery_method || choice.delivery_details) && (
                    <span className="ml-2 text-xs text-bambu-gray">
                      {[choice.delivery_method, choice.delivery_details].filter(Boolean).join(' · ')}
                    </span>
                  )}
                </button>
              </li>
            ))
          )}
        </ul>
      )}
    </div>
  );
}

/** The box: what keeping the recipient does is the server's plan; its default follows the plan. */
function KeepAsContact({
  customerId,
  value,
  onChange,
}: {
  customerId: number;
  value: FulfilmentRecipient;
  onChange: (next: FulfilmentRecipient) => void;
}) {
  const { t } = useTranslation();
  const current = {
    name: value.name,
    phone: value.phone,
    delivery_method: value.delivery_method,
    delivery_details: value.delivery_details,
    contact_id: value.contact_id ?? null,
  };
  const asked = useSettled(current);
  // Until the typing settles, the plan answers for the previous recipient: nothing is kept on it.
  const settled = (Object.keys(current) as (keyof typeof current)[]).every((key) => current[key] === asked[key]);
  const planned = useQuery({
    queryKey: ['contact-plan', customerId, asked],
    queryFn: () => api.getContactPlan(customerId, asked),
    retry: false,
  });
  const plan: ContactPlan | undefined = planned.data;
  // The person's own choice holds while the plan stays the same; a new plan starts from its default.
  const [choice, setChoice] = useState<{ action: ContactPlan['action']; checked: boolean } | null>(null);
  const fallback = plan?.action === 'update_delivery' || (plan?.action === 'create' && !plan.has_contacts);
  const checked =
    settled && plan && plan.action !== 'none' ? (choice?.action === plan.action ? choice.checked : fallback) : false;
  useEffect(() => {
    if ((value.save_as_contact ?? false) !== checked) onChange({ ...value, save_as_contact: checked });
  }, [checked, value, onChange]);
  if (!plan || plan.action === 'none') return null;
  const label =
    plan.action === 'create'
      ? t('orders.fulfil.saveAsContact')
      : t('orders.fulfil.updateContactDelivery', { name: plan.contact_name ?? '' });
  return (
    <label className="col-span-full flex items-start gap-2 text-sm">
      <input
        type="checkbox"
        className="mt-0.5"
        checked={checked}
        disabled={!settled}
        onChange={(e) => setChoice({ action: plan.action, checked: e.target.checked })}
        aria-label={label}
      />
      <span className="text-white">{label}</span>
    </label>
  );
}
