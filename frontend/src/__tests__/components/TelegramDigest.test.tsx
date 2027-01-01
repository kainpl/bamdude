import { afterEach, expect, it, vi } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { render } from '../utils';
import { api, type TelegramChat } from '../../api/client';
import { AddTelegramChatModal } from '../../components/AddTelegramChatModal';

afterEach(() => vi.restoreAllMocks());

it('keeps the full list by default and only offers costs on a production digest', async () => {
  const chat = { id: 12, chat_id: 123, provider_id: 5, daily_digest: true } as TelegramChat;
  vi.spyOn(api, 'getGroups').mockResolvedValue([]);
  vi.spyOn(api, 'getUsers').mockResolvedValue([]);
  vi.spyOn(api, 'getTelegramEvents').mockResolvedValue([]);
  vi.spyOn(api, 'getPrinters').mockResolvedValue([]);
  vi.spyOn(api, 'getNotificationProviders').mockResolvedValue([]);
  const save = vi.spyOn(api, 'updateTelegramChat').mockResolvedValue(chat);
  render(<AddTelegramChatModal chat={chat} providerId={5} onClose={vi.fn()} />);
  const select = screen.getByRole('combobox', { name: /Digest format/ });
  expect(select).toHaveValue('full');
  const user = userEvent.setup();
  await user.selectOptions(select, 'compact');
  expect(screen.queryByText('Include costs')).toBeNull();
  await user.selectOptions(select, 'production');
  const costs = screen.getByRole('switch', { name: 'Include costs' });
  expect(costs).not.toBeChecked();
  await user.click(costs);
  await user.click(screen.getByRole('button', { name: /Save/ }));
  await waitFor(() => expect(save).toHaveBeenCalledWith(12, expect.objectContaining({
    daily_digest: true, digest_format: 'production', digest_finance: true,
  })));
});
