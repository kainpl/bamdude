/**
 * The Kotushkin settings card: Connect shows the code to confirm on kotushkin.com, a connected card says how many
 * filament kinds' prices are open this week and disconnects after a confirmation, and somebody who is not an
 * administrator is told who connects it.
 */
import { describe, it, expect } from 'vitest';
import { screen, waitFor, fireEvent } from '@testing-library/react';
import { http, HttpResponse } from 'msw';

import { server } from '../mocks/server';
import { render } from '../utils';
import { KotushkinSettings } from '../../components/KotushkinSettings';

const PAIRING = {
  user_code: 'K7MQ-4XHT-9RPB-2WZC',
  verification_uri: 'https://kotushkin.com/connect',
  verification_uri_complete: 'https://kotushkin.com/connect?code=K7MQ-4XHT-9RPB-2WZC',
  interval: 5,
  expires_at: '2099-01-01T00:15:00Z',
};

const items = (used: number, ids: number[] = []) => ({ used, max: 5, ids, next_free_at: null });

const status = (extra: Record<string, unknown> = {}) =>
  HttpResponse.json({
    connected: false,
    connected_at: null,
    pairing: null,
    pairing_in_progress: false,
    items: items(0),
    ...extra,
  });

describe('KotushkinSettings', () => {
  it('shows the code and the link to confirm it after Connect', async () => {
    let started = false;
    server.use(
      http.get('/api/v1/kotushkin/status', () =>
        started ? status({ pairing: PAIRING, pairing_in_progress: true }) : status(),
      ),
      http.post('/api/v1/kotushkin/device/start', () => {
        started = true;
        return HttpResponse.json(PAIRING);
      }),
      http.post('/api/v1/kotushkin/device/poll', () =>
        HttpResponse.json({ status: 'authorization_pending', connected: false, interval: 5 }),
      ),
    );
    render(<KotushkinSettings />);

    fireEvent.click(await screen.findByRole('button', { name: /connect kotushkin/i }));

    expect(await screen.findByText(PAIRING.user_code)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /open kotushkin\.com/i })).toHaveAttribute(
      'href',
      PAIRING.verification_uri_complete,
    );
  });

  it('says how many kinds are open this week and disconnects after a confirmation', async () => {
    let disconnected = false;
    server.use(
      http.get('/api/v1/kotushkin/status', () =>
        disconnected
          ? status()
          : status({ connected: true, connected_at: '2026-12-10T10:00:00Z', items: items(2, [11, 12]) }),
      ),
      http.post('/api/v1/kotushkin/disconnect', () => {
        disconnected = true;
        return HttpResponse.json({ success: true });
      }),
    );
    render(<KotushkinSettings />);

    expect(await screen.findByText('Prices opened this week: 2 of 5 filament kinds.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Disconnect' }));
    const confirm = await screen.findAllByRole('button', { name: 'Disconnect' });
    fireEvent.click(confirm[confirm.length - 1]);

    await waitFor(() => expect(disconnected).toBe(true));
    expect(await screen.findByRole('button', { name: /connect kotushkin/i })).toBeInTheDocument();
  });

  it('tells somebody who is not an administrator who connects it', async () => {
    server.use(
      http.get('/api/v1/auth/status', () => HttpResponse.json({ auth_enabled: true, requires_setup: false })),
      http.get('/api/v1/auth/me', () =>
        HttpResponse.json({
          id: 3,
          username: 'operator',
          role: 'user',
          is_active: true,
          is_admin: false,
          groups: [{ id: 2, name: 'Operators' }],
          permissions: ['settings:read', 'inventory:read'],
          created_at: '2024-01-01T00:00:00Z',
        }),
      ),
      http.get('/api/v1/kotushkin/status', () => status()),
    );
    render(<KotushkinSettings />);

    expect(await screen.findByText('An administrator can connect Kotushkin here.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /connect kotushkin/i })).not.toBeInTheDocument();
  });
});
