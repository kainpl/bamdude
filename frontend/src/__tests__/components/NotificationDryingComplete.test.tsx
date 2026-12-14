/**
 * «AMS Drying Complete» (upstream #3714): a provider event, off by default.
 *
 * The toggles walk `GET /notifications/events`, so the event needs no switch
 * of its own in the card or the dialog; what is pinned here is that its row
 * carries the right label, starts off for a new provider, saves under its own
 * flag and shows a chip once subscribed.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import { render } from '../utils';
import { NotificationProviderCard } from '../../components/NotificationProviderCard';
import { ProviderEventToggles } from '../../components/ProviderEventToggles';
import { api } from '../../api/client';
import type { NotificationProvider } from '../../api/client';
import { PROVIDER_EVENTS } from '../fixtures/providerEvents';

function provider(over: Partial<NotificationProvider> = {}): NotificationProvider {
  return {
    id: 1,
    name: 'ntfy',
    provider_type: 'ntfy',
    enabled: true,
    config: { topic: 'bamdude' },
    quiet_hours_enabled: false,
    attach_photo: true,
    daily_digest_enabled: false,
    created_at: '2026-12-14T10:00:00Z',
    updated_at: '2026-12-14T10:00:00Z',
    ...over,
  } as NotificationProvider;
}

describe('AMS Drying Complete', () => {
  beforeEach(() => vi.restoreAllMocks());

  it('is an AMS event that is off for a new provider', () => {
    const row = PROVIDER_EVENTS.find((event) => event.flag === 'on_ams_drying_complete');
    expect(row).toMatchObject({ group: 'ams', default: false, event_types: ['ams_drying_complete'] });
  });

  it('is offered with its own label and description', async () => {
    render(<ProviderEventToggles value={{}} onChange={() => undefined} />);

    expect(await screen.findByRole('switch', { name: 'AMS Drying Complete' })).toHaveAttribute('aria-checked', 'false');
    expect(
      screen.getByText('Notify when an AMS drying cycle finishes; stopped or interrupted cycles are excluded'),
    ).toBeInTheDocument();
  });

  it('saves under its own flag from the provider card', async () => {
    const update = vi.spyOn(api, 'updateNotificationProvider').mockResolvedValue(provider());

    render(<NotificationProviderCard provider={provider()} onEdit={() => {}} />);
    await userEvent.click(await screen.findByRole('button', { name: /Event Settings/i }));
    await userEvent.click(await screen.findByRole('switch', { name: 'AMS Drying Complete' }));

    expect(update).toHaveBeenCalledWith(1, { on_ams_drying_complete: true });
  });

  it('shows a chip only while subscribed', async () => {
    const { unmount } = render(
      <NotificationProviderCard provider={provider({ on_ams_drying_complete: true })} onEdit={() => {}} />,
    );
    expect(await screen.findByText('AMS Drying Complete')).toBeInTheDocument();
    unmount();

    render(<NotificationProviderCard provider={provider({ on_ams_drying_complete: false })} onEdit={() => {}} />);
    await screen.findByRole('button', { name: /Event Settings/i });
    expect(screen.queryByText('AMS Drying Complete')).not.toBeInTheDocument();
  });
});
