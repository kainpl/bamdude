import { Profiler, useEffect, useState } from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { render } from '../../../utils';
import { api } from '../../../../api/client';
import type { ContactPlan, FulfilmentRecipient } from '../../../../api/client';
import { RecipientFields } from '../../../../components/projects/fulfilment/RecipientFields';

const perms = vi.hoisted(() => ({ granted: new Set<string>() }));
vi.mock('../../../../contexts/AuthContext', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../../contexts/AuthContext')>()),
  useAuth: () => ({ isAdmin: false, hasPermission: (p: string) => perms.granted.has(p) }),
}));

const empty: FulfilmentRecipient = { name: null, phone: null, delivery_method: null, delivery_details: null };
const ivan = {
  id: 7,
  code: 'CT-0007',
  name: 'Ivan',
  phone: '+380 67 123',
  delivery_method: 'Nova Poshta',
  delivery_details: 'Branch 5',
};

let last: FulfilmentRecipient = empty;
const record = (value: FulfilmentRecipient) => {
  last = value;
};
function Harness({ start = empty, customerId = 1 }: { start?: FulfilmentRecipient; customerId?: number | null }) {
  const [value, setValue] = useState<FulfilmentRecipient>(start);
  useEffect(() => record(value), [value]);
  return <RecipientFields value={value} onChange={setValue} customerId={customerId} />;
}

const plan = (p: Partial<ContactPlan>): ContactPlan => ({
  action: 'none',
  contact_id: null,
  contact_name: null,
  has_contacts: true,
  ...p,
});

describe('RecipientFields — the customer contacts', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    perms.granted = new Set(['customers:read', 'customers:update']);
    last = empty;
    vi.spyOn(api, 'getDeliveryMethods').mockResolvedValue([{ id: 1, name: 'Nova Poshta', position: 0, contacts_count: 1 }]);
    vi.spyOn(api, 'getContactPlan').mockResolvedValue(plan({ action: 'none' }));
  });

  it('picking a contact fills the four fields', async () => {
    const search = vi.spyOn(api, 'searchCustomerRecipients').mockResolvedValue([ivan]);
    render(<Harness />);
    fireEvent.change(screen.getByLabelText('Pick from contacts'), { target: { value: 'iva' } });
    fireEvent.click(await screen.findByRole('button', { name: /Ivan/ }));
    expect(search).toHaveBeenCalledWith(1, 'iva');
    expect(last).toMatchObject({
      name: 'Ivan',
      phone: '+380 67 123',
      delivery_method: 'Nova Poshta',
      delivery_details: 'Branch 5',
      contact_id: 7,
    });
  });

  it('offers to save a new person, checked when the customer has no contacts', async () => {
    vi.spyOn(api, 'getContactPlan').mockResolvedValue(plan({ action: 'create', has_contacts: false }));
    render(<Harness start={{ ...empty, name: 'Petro' }} />);
    const box = await screen.findByRole('checkbox', { name: 'Save as the customer’s contact' });
    expect(box).toBeChecked();
    await waitFor(() => expect(last.save_as_contact).toBe(true));
    fireEvent.click(box);
    await waitFor(() => expect(last.save_as_contact).toBe(false));
  });

  it('a new person for a customer with contacts is offered unchecked', async () => {
    vi.spyOn(api, 'getContactPlan').mockResolvedValue(plan({ action: 'create', has_contacts: true }));
    render(<Harness start={{ ...empty, name: 'Petro' }} />);
    expect(await screen.findByRole('checkbox', { name: 'Save as the customer’s contact' })).not.toBeChecked();
    expect(last.save_as_contact ?? false).toBe(false);
  });

  it('offers to update the delivery of the same person, checked', async () => {
    vi.spyOn(api, 'getContactPlan').mockResolvedValue(
      plan({ action: 'update_delivery', contact_id: 7, contact_name: 'Ivan' }),
    );
    render(<Harness start={{ ...empty, name: 'Ivan', delivery_details: 'Branch 9' }} />);
    expect(await screen.findByRole('checkbox', { name: 'Update the delivery of contact Ivan' })).toBeChecked();
    await waitFor(() => expect(last.save_as_contact).toBe(true));
  });

  it('sends no save while the box still answers for the previous recipient', async () => {
    vi.spyOn(api, 'getContactPlan').mockResolvedValue(
      plan({ action: 'update_delivery', contact_id: 7, contact_name: 'Ivan' }),
    );
    render(<Harness start={{ ...empty, name: 'Ivan', delivery_details: 'Branch 9' }} />);
    await waitFor(() => expect(last.save_as_contact).toBe(true));
    fireEvent.change(screen.getByLabelText('Phone'), { target: { value: '099' } });
    expect(last.save_as_contact).toBe(false);
  });

  it('stops rendering once the typing has settled', async () => {
    vi.spyOn(api, 'getContactPlan').mockResolvedValue(plan({ action: 'create', has_contacts: false }));
    let commits = 0;
    render(
      <Profiler id="fields" onRender={() => (commits += 1)}>
        <Harness start={{ ...empty, name: 'Petro' }} />
      </Profiler>,
    );
    await screen.findByRole('checkbox');
    await new Promise((r) => setTimeout(r, 400));
    const settled = commits;
    await new Promise((r) => setTimeout(r, 1000));
    expect(commits).toBe(settled);
  });

  it('shows no box for the same person with the same delivery', async () => {
    const asked = vi.spyOn(api, 'getContactPlan').mockResolvedValue(plan({ action: 'none' }));
    render(<Harness start={{ ...empty, name: 'Ivan' }} />);
    await waitFor(() => expect(asked).toHaveBeenCalled());
    expect(screen.queryByRole('checkbox')).toBeNull();
  });

  it('shows no box and no search without the rights', async () => {
    perms.granted = new Set();
    const asked = vi.spyOn(api, 'getContactPlan');
    render(<Harness start={{ ...empty, name: 'Petro' }} />);
    expect(screen.queryByLabelText('Pick from contacts')).toBeNull();
    await new Promise((r) => setTimeout(r, 400));
    expect(asked).not.toHaveBeenCalled();
    expect(screen.queryByRole('checkbox')).toBeNull();
  });

  it('changing the name or phone forgets the picked contact', async () => {
    vi.spyOn(api, 'searchCustomerRecipients').mockResolvedValue([ivan]);
    render(<Harness />);
    fireEvent.change(screen.getByLabelText('Pick from contacts'), { target: { value: 'iva' } });
    fireEvent.click(await screen.findByRole('button', { name: /Ivan/ }));
    expect(last.contact_id).toBe(7);
    fireEvent.change(screen.getByLabelText('Recipient name'), { target: { value: 'Ivan P.' } });
    expect(last.contact_id ?? null).toBeNull();
  });
});
