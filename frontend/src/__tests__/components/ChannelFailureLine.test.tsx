/**
 * A card says itself which message was not delivered and why (spec notification-channel-failure).
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import { render } from '../utils';
import { NotificationLogViewer } from '../../components/NotificationLogViewer';
import { NotificationProviderCard } from '../../components/NotificationProviderCard';
import { TelegramChatCard } from '../../components/TelegramChatCard';
import { api } from '../../api/client';
import type { NotificationLogEntry, NotificationProvider, TelegramChat } from '../../api/client';
import { PROVIDER_EVENTS } from '../fixtures/providerEvents';

const FAILING = {
  failing_since: '2026-12-29T02:10:00Z',
  failure_last_at: '2026-12-29T03:20:00Z',
  failure_kind: 'delivery' as const,
  failure_reason: 'no connection to the service (name not resolved)',
};

function provider(over: Partial<NotificationProvider> = {}): NotificationProvider {
  return {
    id: 1,
    name: 'Farm channel',
    provider_type: 'ntfy',
    enabled: true,
    config: {},
    quiet_hours_enabled: false,
    attach_photo: true,
    daily_digest_enabled: false,
    last_error: 'HTTP 500',
    last_error_at: '2026-12-29T03:20:00Z',
    last_success: '2026-12-28T12:00:00Z',
    created_at: '2026-09-18T10:00:00Z',
    updated_at: '2026-09-18T10:00:00Z',
    ...over,
  } as NotificationProvider;
}

const chat = (over: Partial<TelegramChat> = {}): TelegramChat =>
  ({
    id: 7,
    chat_id: 42,
    provider_id: 1,
    label: 'Ivan',
    group_id: 1,
    is_active: true,
    notify_events: null,
    ...over,
  }) as TelegramChat;

beforeEach(() => {
  vi.restoreAllMocks();
  vi.spyOn(api, 'getNotificationEvents').mockResolvedValue(PROVIDER_EVENTS);
  vi.spyOn(api, 'getTelegramChats').mockResolvedValue([]);
  vi.spyOn(api, 'getNotificationProviders').mockResolvedValue([]);
});

describe('a failing channel', () => {
  const show = (over: Partial<NotificationProvider>) =>
    render(<NotificationProviderCard provider={provider(over)} onEdit={() => {}} />);

  it('says when and why in words, and drops the bare «Error» mark', async () => {
    show(FAILING);
    const line = await screen.findByRole('status');
    expect(line).toHaveTextContent(/The last message was not delivered: .*2026/);
    expect(line).toHaveTextContent('no connection to the service (name not resolved)');
    expect(screen.queryByText('Error')).toBeNull();
  });

  it('keeps the mark for an error that is no failure, a failed test for one', async () => {
    show({});
    expect(await screen.findByText('Error')).toBeInTheDocument();
    expect(screen.queryByRole('status')).toBeNull();
  });

  it('says only what the bot does when no message was lost', async () => {
    show({
      ...FAILING,
      provider_type: 'telegram',
      failure_last_at: null,
      failure_kind: 'bot_silent',
      bot_state: 'connecting',
    });
    expect(await screen.findByRole('status')).toHaveTextContent(/Telegram does not answer/);
    expect(screen.queryByText('Error')).toBeNull();
  });

  it('says that the integration is off, for no message was lost', async () => {
    const off = { ...FAILING, provider_type: 'homeassistant' as const, failure_kind: 'integration_off' as const };
    const { rerender } = show({ ...off, failure_last_at: null, failure_reason: null });
    expect(await screen.findByRole('status')).toHaveTextContent(/Home Assistant integration is turned off under Settings/);
    expect(screen.queryByText('Error')).toBeNull();

    const own = provider({ ...off, failure_last_at: null, enabled: false });
    rerender(<NotificationProviderCard provider={own} onEdit={() => {}} />);
    expect(screen.queryByRole('status')).toBeNull();
  });

  it('says both when messages are lost too', async () => {
    show({ ...FAILING, provider_type: 'telegram', failure_kind: 'bot_refused', bot_state: 'refused' });
    await waitFor(() => expect(screen.getAllByRole('status')).toHaveLength(2));
  });
});

describe('a failing chat', () => {
  it('says so on its own card', async () => {
    render(<TelegramChatCard chat={chat({ ...FAILING, failure_reason: 'HTTP 403: bot was blocked' })} onEdit={() => {}} />);
    expect(await screen.findByRole('status')).toHaveTextContent(/not delivered: .*HTTP 403: bot was blocked/);
  });

  it('asks for the chats and the channel again after a good test', async () => {
    vi.spyOn(api, 'testTelegramChat').mockResolvedValue({ status: 'sent' } as never);
    const providers = vi.mocked(api.getNotificationProviders);
    render(<TelegramChatCard chat={chat(FAILING)} onEdit={() => {}} />);
    await waitFor(() => expect(providers).toHaveBeenCalledTimes(1));
    await userEvent.setup().click(screen.getByRole('button', { name: 'Test' }));
    await waitFor(() => expect(providers).toHaveBeenCalledTimes(2));
  });
});

describe('the notification log', () => {
  it('says whom a delivered message did not reach', async () => {
    const entry = {
      id: 1,
      provider_id: 1,
      provider_name: 'Farm bot',
      provider_type: 'telegram',
      event_type: 'print_failed',
      title: 'Print failed',
      message: 'Text',
      success: true,
      error_message: 'Ivan: HTTP 403: bot was blocked',
      created_at: '2026-12-29T03:20:00Z',
    } as unknown as NotificationLogEntry;
    vi.spyOn(api, 'getNotificationLogs').mockResolvedValue([entry]);
    render(<NotificationLogViewer onClose={() => {}} />);
    await userEvent.setup().click(await screen.findByRole('button', { name: /Farm bot/ }));
    expect(screen.getByText('Did not reach')).toBeInTheDocument();
    expect(screen.getByText('Ivan: HTTP 403: bot was blocked')).toBeInTheDocument();
  });
});
