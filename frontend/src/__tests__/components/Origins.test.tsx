import { it, vi, expect } from 'vitest';
import { fireEvent, screen } from '@testing-library/react';
import { api } from '../../api/client';
import { NpLookup, Origins } from '../../components/Origins';
import { render } from '../utils';

it('allows a shipper on LAN HTTP to enter and save the key without retaining it in the form', async () => {
  vi.stubGlobal('isSecureContext', false);
  const origins = vi.spyOn(api, 'npOrigins').mockResolvedValue({ configured:false, origins: [] });
  const save = vi.spyOn(api, 'setNpKey').mockResolvedValue({ configured: true });
  try {
    const { container } = render(<Origins userId={123} />);
    const panel = container.querySelector('details')!;
    panel.open = true;
    fireEvent(panel, new Event('toggle'));
    await screen.findByRole('status');
    const input = panel.querySelector('input[type="password"]') as HTMLInputElement;
    expect(input).toBeEnabled();
    fireEvent.change(input, { target: { value: 'sample'.repeat(5) } });
    const button = panel.querySelector('button')!;
    expect(button).toBeEnabled();
    fireEvent.click(button);
    expect(save).toHaveBeenCalledWith('sample'.repeat(5));
    expect(input.value).toBe('');
  } finally {
    origins.mockRestore();
    save.mockRestore();
    vi.unstubAllGlobals();
  }
});

it('checks only the saved key on demand and clears the result when editing', async () => {
  const origins = vi.spyOn(api, 'npOrigins').mockResolvedValue({configured:true, origins: []});
  const check = vi.spyOn(api,'checkNpKey').mockResolvedValue({status:'ok', senders: 68, at_least:false});
  try {
    const { container } = render(<Origins userId={222} />);
    const panel = container.querySelector('details')!;
    panel.open = true;
    fireEvent(panel,new Event('toggle'));
    const button = await screen.findByRole('button',{ name: /Check connection|Перевірити підключення/i });
    expect(check).not.toHaveBeenCalled();
    fireEvent.click(button);
    expect(await screen.findByText(/68/)).toBeVisible();
    expect(check).toHaveBeenCalledExactlyOnceWith();
    fireEvent.change(panel.querySelector('input[type="password"]')!,{target:{value:'sample'.repeat(5)}});
    expect(screen.queryByText(/68/)).toBeNull();
    expect(button).toBeDisabled();
    fireEvent.change(panel.querySelector('input[type="password"]')!,{target:{value:''}});
    check.mockResolvedValueOnce({status:'denied',senders:null,at_least:false});
    fireEvent.click(button);
    expect(await screen.findByRole('alert')).toHaveTextContent(/denied|відмовила/i);
    check.mockRejectedValueOnce(new Error('PRIVATE'));
    fireEvent.click(button);
    expect(await screen.findByRole('alert')).toHaveTextContent(/session|сесію/i);
    expect(panel).not.toHaveTextContent('PRIVATE');
  } finally {
    check.mockRestore();
    origins.mockRestore();
  }
});

it('requires a choice even for a single branch and clears stale matches', async () => {
  const search = vi.spyOn(api, 'npDirectory').mockResolvedValue({ entries: [{ ref: 'one', name: 'Example' }], has_more: false });
  const choose = vi.fn();
  render(<NpLookup kind="branches" parent="city" value="" choose={choose} />);
  const select = await screen.findByRole('combobox');
  expect(search).toHaveBeenCalledWith('branches', 'city', '', 1);
  expect(choose).not.toHaveBeenCalledWith('one');
  fireEvent.change(select, { target: { value: 'one' } });
  expect(choose).toHaveBeenLastCalledWith('one');
  fireEvent.change(screen.getByRole('textbox'), { target: { value: 'new' } });
  expect(choose).toHaveBeenLastCalledWith('');
  search.mockRestore();
});

it('shows account choices and fills the contact phone without a search', async () => {
  const status = vi.spyOn(api, 'npOrigins').mockResolvedValue({configured:true, origins:[]});
  const search = vi.spyOn(api,'npDirectory').mockImplementation(async kind => ({has_more:false,entries:kind==='senders'
    ? [{ref:'one',name:'Test sender'}] : [{ref:'contact', name:'Test person', phone:'380000000000'}]}));
  try {
    render(<Origins userId={245} />);
    fireEvent.click(await screen.findByRole('button',{name:/Add .*|Додати місце/i}));
    fireEvent.click(await screen.findByText('Test sender'));
    expect(search).toHaveBeenCalledWith('senders',undefined,'',1);
    fireEvent.click(await screen.findByText('Test person'));
    expect(screen.getByDisplayValue('380000000000')).toBeVisible();
    expect(search).toHaveBeenCalledWith('contacts','one','',1);
  } finally {status.mockRestore();search.mockRestore();}
});
