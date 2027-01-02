import { afterEach, expect, it, vi } from 'vitest';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { api, type NpEntry } from '../../api/client';
import { NpPreview } from '../../components/projects/fulfilment/NpPreview';
import { deliveryHints } from '../../components/projects/fulfilment/useDirectoryMatch';
import { render } from '../utils';

vi.mock('../../contexts/AuthContext', async importOriginal => ({
  ...await importOriginal<typeof import('../../contexts/AuthContext')>(),
  useAuth: () => ({ user: { id: 12 } }),
}));

const source = {
  name: 'Приклад Тест', phone: '0500000000', delivery_method: null,
  delivery_details: 'місто Стрий, Львівська область, Відділення №12', rest: null,
  locality: 'місто Стрий', region: 'Львівська область', np_branch: 'Відділення №12: тест',
};
const rows: Record<string, NpEntry[]> = {
  cities: [{ ref: 'c', name: 'Стрий, Львівська, місто' }],
  branches: [{ ref: 'b', city: 'c', name: 'Відділення №12: тест' }],
  recipients: [{ ref: 'r', name: source.name }],
  contacts: [{ ref: 'p', name: source.name, phone: '380500000000' }],
};
const boxes = [{ name: 'S', count: 3, gross_g: 1500, tare_g: 0, units: null, length_mm: 100, width_mm: 200, height_mm: 100 }];
afterEach(() => vi.restoreAllMocks());

function show(options = rows, full = false, allow = false, name = source.name) {
  const confirm = vi.fn();
  vi.spyOn(api, 'npOrigins').mockResolvedValue({ configured: true, creation_enabled: true, private_recipient_enabled: allow, origins: [{
    name: 'Default', sender: 'sender', contact: 'contact', phone: '', city: 'home', address: 'office',
    kind: 'Warehouse', payer: 'Sender', payment: 'Cash', declared_uah: 500,
  }] });
  const lookup = vi.spyOn(api, 'npDirectory').mockImplementation(async kind => ({
    entries: options[kind] ?? [], has_more: full && kind === 'recipients',
  }));
  const quote = vi.spyOn(api, 'npQuote').mockResolvedValue({
    places: 3, gross_g: 4500, volume_g: 1000, declared_uah: 9, payer: 'Sender', issues: [], cost_uah: '123',
  });
  const view = render(<NpPreview person={{...source, name}} source={source} boxes={boxes} units={9}
    suggestedContents="sample" confirm={confirm} />);
  const details = view.container.querySelector('details')!;
  details.open = true;
  fireEvent(details, new Event('toggle'));
  return { confirm, lookup, quote, ...view };
}

it('quotes the saved origin and exact destination without a search press, but never books automatically', async () => {
  const { lookup, quote, confirm } = show();
  await waitFor(() => expect(quote).toHaveBeenCalledTimes(1), { timeout: 4000 });
  expect(quote).toHaveBeenCalledWith(expect.objectContaining({ city: 'c', branch: 'b', origin: 'Default', units: 9, declared_uah: 500 }));
  expect(lookup).toHaveBeenCalledWith('branches', 'c', '12', 1);
  expect(lookup).toHaveBeenCalledWith('contacts', 'r', '380500000000', 1);
  expect(confirm).not.toHaveBeenCalled();
  expect(screen.getByDisplayValue('sample')).toBeInTheDocument();
  const button = await screen.findByRole('button', { name: /123/ });
  fireEvent.click(button);
  expect(confirm).toHaveBeenCalledWith(expect.objectContaining({ recipient: 'r', contact: 'p', description: 'sample' }));
});

it('asks for a choice between namesakes and waits before reading contacts', async () => {
  const { lookup } = show({ ...rows, recipients: [...rows.recipients, { ref: 'r2', name: source.name }] });
  const list = (await screen.findAllByRole('option', { name: source.name }))[0].closest('select')!;
  expect(list.value).toBe('');
  expect(lookup.mock.calls.some(call => call[0] === 'contacts')).toBe(false);
  fireEvent.change(list, { target: { value: 'r2' } });
  await waitFor(() => expect(lookup).toHaveBeenCalledWith('contacts', 'r2', '380500000000', 1));
});

it('never silently chooses a recipient on a full directory page', async () => {
  const { lookup } = show({ ...rows, recipients: [...rows.recipients,
    ...Array.from({ length: 48 }, (_, i) => ({ ref: String(i), name: 'Other ' + i }))] }, true);
  const option = await screen.findByRole('option', { name: source.name });
  expect(option.closest('select')!.value).toBe('');
  expect(lookup.mock.calls.some(call => call[0] === 'contacts')).toBe(false);
});

it('rejects a different region, a locker, a partial number, a different phone or a changed address', () => {
  const match = deliveryHints(source, source);
  expect(match.cities({ ref: 'c', name: 'Стрий, Інша, місто' })).toBe(false);
  expect(match.branches({ ref: 'b', name: 'Відділення №123' })).toBe(false);
  expect(match.branches({ ref: 'b', name: 'Поштомат №12' })).toBe(false);
  expect(match.contacts({ ref: 'p', name: source.name, phone: '380500000001' })).toBe(false);
  expect(deliveryHints({ ...source, delivery_details: 'changed' }, source).city).toBe('');
});

it('does not pick another private contact with the same name and a different phone', () => {
  const hints = deliveryHints(source, source);
  expect(hints.recipients({ ref: 'p', name: source.name, phone: '380500000001' })).toBe(false);
  expect(hints.recipients({ ref: 'p', name: source.name, phone: '380500000000' })).toBe(true);
});


it('prepares a private recipient only after an explicit choice and never saves during a quote', async () => {
  const { confirm } = show({ ...rows, recipients: [] }, false, true);
  fireEvent.click(await screen.findByRole('checkbox', { name: /Use the recipient/ }));
  expect(await screen.findByText(/If missing/)).toHaveTextContent(source.name);
  expect(confirm).not.toHaveBeenCalled();
  fireEvent.click(await screen.findByRole('button', { name: /123/ }));
  expect(confirm).toHaveBeenCalledWith(expect.objectContaining({ private_recipient: true }));
  expect(confirm.mock.calls[0][0]).not.toHaveProperty('contact');
});

it('warns about Latin letters before confirmation', async () => {
  const { confirm } = show({ ...rows, recipients: [] }, false, true, 'Test Person');
  fireEvent.click(await screen.findByRole('checkbox', { name: /Use the recipient/ }));
  expect(await screen.findByRole('alert')).toHaveTextContent(/Ukrainian/);
  expect(await screen.findByRole('button', { name: /123/ })).toBeDisabled();
  expect(confirm).not.toHaveBeenCalled();
});

it('does not match the same phone under a different surname', () => {
  expect(deliveryHints(source, source).contacts({ref:'other',name:'Інший Тест',phone:source.phone})).toBe(false);
});
