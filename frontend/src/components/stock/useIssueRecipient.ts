import { useEffect, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { api } from '../../api/client';
import type { CustomerContact, FulfilmentRecipient } from '../../api/client';

/** A contact as the recipient an issue starts from (spec workshop-order-issue, rule 16). */
function recipientOf(contact: CustomerContact | undefined): FulfilmentRecipient {
  return {
    name: contact?.name ?? null,
    phone: contact?.phone ?? null,
    delivery_method: contact?.delivery_method_name ?? null,
    delivery_details: contact?.delivery_details ?? null,
    contact_id: contact?.id ?? null,
  };
}

/**
 * Who an issue goes to: the customer, the recipient (starting as the customer's main
 * contact) and the waybill. ⚠️ Each pick is read now (G08): a customer read a minute ago is
 * not this pick's answer. An edit of the recipient belongs to the customer it was made for,
 * so picking another customer starts from THAT one's contact again, and contacts that arrive
 * later never overwrite what was typed.
 */
export function useIssueRecipient() {
  const [customerId, setCustomerId] = useState<number | null>(null);
  const [waybill, setWaybill] = useState('');
  const [recipientEdit, setRecipientEdit] = useState<{ customerId: number; value: FulfilmentRecipient } | null>(null);
  const contacts = useQuery({
    queryKey: ['customer-recipient', customerId],
    queryFn: () => api.getCustomer(customerId as number),
    enabled: customerId != null,
    retry: false,
  });
  useEffect(() => {
    if (customerId != null) void contacts.refetch({ cancelRefetch: false });
    // The customer is the trigger.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [customerId]);
  const recipient =
    recipientEdit && recipientEdit.customerId === customerId
      ? recipientEdit.value
      : recipientOf(contacts.data?.id === customerId ? contacts.data?.contacts[0] : undefined);
  const editRecipient = (value: FulfilmentRecipient) => {
    if (customerId != null) setRecipientEdit({ customerId, value });
  };
  return { customerId, setCustomerId, waybill, setWaybill, recipient, editRecipient, contacts };
}

export type IssueRecipientState = ReturnType<typeof useIssueRecipient>;
