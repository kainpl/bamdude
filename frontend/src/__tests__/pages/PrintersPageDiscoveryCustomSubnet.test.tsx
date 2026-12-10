/**
 * Discovery — custom-subnet picker (#1564).
 *
 * Reporters with a printer behind a router on a different L3 segment
 * (e.g. BamDude on 192.168.1.0/24, printer on 10.1.1.0/24) couldn't
 * scan that subnet because:
 *   - SSDP multicast doesn't cross routers
 *   - The Docker-mode subnet input was the only path that accepted a
 *     CIDR, and it was hidden in native mode
 *
 * The fix surfaces the subnet picker in native mode too and adds a
 * "Custom..." option that reveals a CIDR text input. Picking it routes
 * through startSubnetScan(cidr) instead of startDiscovery().
 */

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { render } from '../utils';
import { AddPrinterModal } from '../../pages/PrintersPage';
import { http, HttpResponse } from 'msw';
import { server } from '../mocks/server';

describe('AddPrinterModal – custom subnet (#1564)', () => {
  let scanCalls: { subnet: string; timeout: number }[];
  let ssdpStarted: boolean;
  let setItemSpy: ReturnType<typeof vi.spyOn>;

  beforeEach(() => {
    scanCalls = [];
    ssdpStarted = false;
    // Our test env uses jsdom's real localStorage (see setup.ts), so clear
    // persisted state and spy on setItem rather than mocking the whole API.
    localStorage.clear();
    setItemSpy = vi.spyOn(Storage.prototype, 'setItem');
    server.use(
      // Native install with one detected subnet.
      http.get('/api/v1/discovery/info', () =>
        HttpResponse.json({
          is_docker: false,
          ssdp_running: false,
          scan_running: false,
          subnets: ['192.168.1.0/24'],
        }),
      ),
      http.post('/api/v1/discovery/start', () => {
        ssdpStarted = true;
        return HttpResponse.json({ running: true });
      }),
      http.post('/api/v1/discovery/stop', () =>
        HttpResponse.json({ running: false }),
      ),
      http.post('/api/v1/discovery/scan', async ({ request }) => {
        const body = (await request.json()) as { subnet: string; timeout: number };
        scanCalls.push(body);
        return HttpResponse.json({ running: true, scanned: 0, total: 254 });
      }),
      http.post('/api/v1/discovery/scan/stop', () =>
        HttpResponse.json({ running: false, scanned: 0, total: 0 }),
      ),
      http.get('/api/v1/discovery/scan/status', () =>
        HttpResponse.json({ running: false, scanned: 254, total: 254 }),
      ),
      http.get('/api/v1/discovery/printers', () => HttpResponse.json([])),
    );
  });

  afterEach(() => {
    setItemSpy.mockRestore();
  });

  it('renders the subnet picker even on a native (non-Docker) install', async () => {
    render(
      <AddPrinterModal
        onClose={() => {}}
        onAdd={() => {}}
        existingSerials={[]}
      />,
    );

    // The picker is now ungated; the detected subnet shows in the
    // dropdown alongside the "Custom..." sentinel.
    await waitFor(() => {
      expect(
        screen.getByRole('option', { name: '192.168.1.0/24' }),
      ).toBeInTheDocument();
    });
    expect(
      screen.getByRole('option', { name: /custom subnet/i }),
    ).toBeInTheDocument();
  });

  it('routes a custom CIDR through startSubnetScan, not SSDP', async () => {
    const user = userEvent.setup();
    render(
      <AddPrinterModal
        onClose={() => {}}
        onAdd={() => {}}
        existingSerials={[]}
      />,
    );

    // Wait for discoveryApi.getInfo() to populate the dropdown.
    await waitFor(() => {
      expect(
        screen.getByRole('option', { name: '192.168.1.0/24' }),
      ).toBeInTheDocument();
    });

    // Pick the "Custom..." sentinel. Scope by display value because the
    // modal also has a model <select>.
    const select = screen.getByDisplayValue('192.168.1.0/24') as HTMLSelectElement;
    await user.selectOptions(select, '__custom__');

    // The CIDR text input appears (aria-labelled "Custom subnet (CIDR)").
    const cidrInput = await screen.findByLabelText(/custom subnet \(cidr\)/i);
    await user.clear(cidrInput);
    await user.type(cidrInput, '10.1.1.0/24');

    // Click the scan button — labelled "Scan Subnet..." now, not
    // "Discover Printers on Network", because the user picked custom.
    const scanButton = screen.getByRole('button', { name: /scan subnet/i });
    await user.click(scanButton);

    await waitFor(() => {
      expect(scanCalls.length).toBe(1);
    });
    expect(scanCalls[0].subnet).toBe('10.1.1.0/24');
    // SSDP must not start when a custom CIDR is in play — multicast
    // can't reach the foreign subnet anyway.
    expect(ssdpStarted).toBe(false);
    // And we persist the choice so the user doesn't retype next time.
    expect(setItemSpy).toHaveBeenCalledWith(
      'bamdude.discovery.customSubnet',
      '10.1.1.0/24',
    );
  });

  it('shows why a subnet was not scanned, instead of an empty result', async () => {
    // The scan runs in the background, so a subnet it cannot take whole is
    // refused when it starts – and that refusal is what the person reads.
    const refusal =
      'The subnet 10.10.0.0/19 is too large to scan – the largest is /20. Enter the part of the network the printers are in, for example a /22 or a /24.';
    server.use(
      http.post('/api/v1/discovery/scan', () =>
        HttpResponse.json({ detail: refusal }, { status: 422 }),
      ),
    );
    const user = userEvent.setup();
    render(
      <AddPrinterModal
        onClose={() => {}}
        onAdd={() => {}}
        existingSerials={[]}
      />,
    );

    await waitFor(() => {
      expect(
        screen.getByRole('option', { name: '192.168.1.0/24' }),
      ).toBeInTheDocument();
    });
    const select = screen.getByDisplayValue('192.168.1.0/24') as HTMLSelectElement;
    await user.selectOptions(select, '__custom__');
    const cidrInput = await screen.findByLabelText(/custom subnet \(cidr\)/i);
    await user.clear(cidrInput);
    await user.type(cidrInput, '10.10.0.0/19');
    await user.click(screen.getByRole('button', { name: /scan subnet/i }));

    expect(await screen.findByText(refusal)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /scan subnet/i })).toBeEnabled();
  });

  it('preserves the default SSDP path when the user keeps a detected subnet', async () => {
    const user = userEvent.setup();
    render(
      <AddPrinterModal
        onClose={() => {}}
        onAdd={() => {}}
        existingSerials={[]}
      />,
    );

    await waitFor(() => {
      expect(
        screen.getByRole('option', { name: '192.168.1.0/24' }),
      ).toBeInTheDocument();
    });

    // Don't change the selection — default is the detected subnet.
    const scanButton = screen.getByRole('button', {
      name: /discover printers on network/i,
    });
    await user.click(scanButton);

    await waitFor(() => {
      expect(ssdpStarted).toBe(true);
    });
    expect(scanCalls.length).toBe(0);
  });
});
