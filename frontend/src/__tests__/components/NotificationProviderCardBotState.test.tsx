/**
 * The Telegram card says when its bot takes no commands.
 *
 * Notifications reach the chats without a running bot, and one delivered after an error hides the
 * card's «Error» mark: a bot that never started looked healthy here.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen } from '@testing-library/react';

import { render } from '../utils';
import { NotificationProviderCard } from '../../components/NotificationProviderCard';
import { api } from '../../api/client';
import type { NotificationProvider } from '../../api/client';
import { PROVIDER_EVENTS } from '../fixtures/providerEvents';

function telegram(over: Partial<NotificationProvider> = {}): NotificationProvider {
  return {
    id: 1,
    name: 'Farm bot',
    provider_type: 'telegram',
    enabled: true,
    config: {},
    quiet_hours_enabled: false,
    attach_photo: true,
    daily_digest_enabled: false,
    // Delivered after the error: the «Error» mark is gone.
    last_error: 'Cannot connect',
    last_error_at: '2026-12-28T16:41:00Z',
    last_success: '2026-12-29T12:00:00Z',
    created_at: '2026-09-18T10:00:00Z',
    updated_at: '2026-09-18T10:00:00Z',
    ...over,
  } as NotificationProvider;
}

const show = (over: Partial<NotificationProvider>) =>
  render(<NotificationProviderCard provider={telegram(over)} onEdit={() => {}} />);

describe('NotificationProviderCard – the bot takes no commands', () => {
  beforeEach(() => {
    vi.spyOn(api, 'getNotificationEvents').mockResolvedValue(PROVIDER_EVENTS);
    vi.spyOn(api, 'getTelegramChats').mockResolvedValue([]);
  });

  it.each([
    ['connecting', /Telegram does not answer\. BamDude keeps trying/],
    ['refused', /does not accept its token/],
    ['conflict', /token is in use elsewhere/],
  ] as const)('%s: says why, with what Telegram said', async (bot_state, text) => {
    show({ bot_state, bot_error: 'What the server saw' });
    const status = await screen.findByRole('status');
    expect(status).toHaveTextContent(text);
    expect(status).toHaveTextContent('What the server saw');
  });

  it.each([
    ['a running bot', { bot_state: 'running' as const }],
    ['a switched-off provider', { enabled: false, bot_state: null }],
    ['a server that does not tell', {}],
  ])('says nothing for %s', async (_name, over) => {
    show(over);
    await screen.findByText('Farm bot');
    expect(screen.queryByRole('status')).toBeNull();
  });
});
