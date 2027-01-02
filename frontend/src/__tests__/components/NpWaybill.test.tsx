import { afterEach, it, vi, expect } from 'vitest';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { api, ApiError } from '../../api/client';
import { NpWaybill } from '../../components/stock/NpWaybill';
import { render } from '../utils';

afterEach(() => { vi.restoreAllMocks(); });

async function openNote(code: string) {
  const state = vi.spyOn(api, 'npBooking').mockResolvedValue({
    issue_id: 7, operation: 'example', waybill: null, places: 1, needs_check: true,
  });
  const release = vi.spyOn(api, 'releaseNpBooking')
    .mockRejectedValueOnce(new ApiError('Carrier result', code === 'np_unavailable' ? 502 : 409, code))
    .mockResolvedValue(undefined);
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
  const { container } = render(<NpWaybill id={7} waybill={null} />);
  await waitFor(() => expect(container.querySelector('details')).not.toBeNull());
  const panel = container.querySelector('details')!;
  panel.open = true;
  fireEvent(panel, new Event('toggle'));
  const button = await screen.findByRole('button', { name: /Check and release|Перевірити й зняти/ });
  fireEvent.click(button);
  await screen.findByText('Carrier result');
  expect(release).toHaveBeenCalledWith(7, 'example', false);
  expect(confirm).not.toHaveBeenCalled();
  return { state, release, confirm };
}

it.each(['np_same_phone', 'np_unavailable', 'np_window', 'np_original'])(
  'offers a second step only after an overridable %s and honors cancel', async code => {
    const { state, release, confirm } = await openNote(code);
    const button = await screen.findByRole('button', { name: /Confirm account check|Підтвердити перевірку/ });
    await waitFor(() => expect(button).toBeEnabled());
    fireEvent.click(button);
    expect(confirm).toHaveBeenCalledOnce();
    expect(release).toHaveBeenCalledOnce();
    confirm.mockReturnValue(true);
    state.mockResolvedValue(null);
    fireEvent.click(button);
    await waitFor(() => expect(release).toHaveBeenLastCalledWith(7, 'example', true));
  },
);

it.each(['np_found', 'np_wait', 'np_owner'])('never offers an override for %s', async code => {
  await openNote(code);
  expect(screen.queryByRole('button', { name: /Confirm account check|Підтвердити перевірку/ })).toBeNull();
});
