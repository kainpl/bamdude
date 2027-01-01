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

it('requires a choice even for a single branch and clears stale matches', async () => {
  const search = vi.spyOn(api, 'npDirectory').mockResolvedValue([{ ref: 'one', name: 'Example' }]);
  const choose = vi.fn();
  render(<NpLookup kind="branches" parent="city" value="" choose={choose} />);
  fireEvent.click(screen.getByRole('button'));
  const select = await screen.findByRole('combobox');
  expect(search).toHaveBeenCalledWith('branches', 'city', '', 1);
  expect(choose).not.toHaveBeenCalledWith('one');
  fireEvent.change(select, { target: { value: 'one' } });
  expect(choose).toHaveBeenLastCalledWith('one');
  fireEvent.change(screen.getByRole('textbox'), { target: { value: 'new' } });
  expect(choose).toHaveBeenLastCalledWith('');
  search.mockRestore();
});
