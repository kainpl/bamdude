/**
 * What configuring a slot by hand does to its spool and to AMS backup compatibility.
 *
 * Reported 2026-12-09: a blue spool (#0066FF) was assigned on a printer that
 * advertises "Generic PETG, black"; the operator configured the slot by hand
 * in Blue #0000FF and the spool silently vanished from the slot. The spool now
 * stays assigned, and the dialog says so, what the backup mode is and what a
 * hand-configured slot loses in it.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, fireEvent, waitFor } from '@testing-library/react';
import { render } from '../utils';
import { ConfigureSlotNotice } from '../../components/ConfigureSlotNotice';
import { api } from '../../api/client';

vi.mock('../../api/client', () => ({
  setAuthToken: vi.fn(),
  getAuthToken: vi.fn(() => 'test-admin-token'),
  api: {
    getAuthStatus: vi.fn().mockResolvedValue({ requires_setup: false }),
    getCurrentUser: vi.fn().mockResolvedValue({ id: 1, username: 'admin', is_admin: true, permissions: [] }),
    getUiPreferences: vi.fn().mockResolvedValue({}),
    getSettings: vi.fn().mockResolvedValue({}),
    getSpoolmanStatus: vi.fn().mockResolvedValue({ enabled: false, connected: false }),
    getAssignments: vi.fn(),
    getPrinter: vi.fn(),
    getPrinterStatus: vi.fn(),
  },
}));

const blueSpool = {
  id: 260,
  printer_id: 2,
  ams_id: 0,
  tray_id: 3,
  spool: { id: 260, brand: 'Jayo', material: 'PETG', subtype: 'Basic', color_name: 'Blue', rgba: '0066FFFF', label_weight: 1000, weight_used: 0 },
};

const maskedStatus = {
  ams: [{
    id: 0,
    tray: [
      { id: 3, tray_type: 'PETG', tray_color: '000000FF', tray_info_idx: 'GFG99', actual: { tray_info_idx: 'P11059e1', tray_type: 'PETG', tray_color: '0066FFFF', cols: [], setting_id: '' } },
    ],
  }],
};

const backupPrinter = {
  id: 2,
  ams_policies: { backup_compatibility: { normalize_color: true, canonical_color_rgba: '000000FF', generic_base_material: true } },
};

function renderNotice(pickedHex: string, onUseSpoolColor = vi.fn()) {
  render(<ConfigureSlotNotice printerId={2} amsId={0} trayId={3} pickedHex={pickedHex} onUseSpoolColor={onUseSpoolColor} />);
  return onUseSpoolColor;
}

describe('ConfigureSlotNotice', () => {
  beforeEach(() => {
    vi.mocked(api.getAssignments).mockResolvedValue([blueSpool] as never);
    vi.mocked(api.getPrinter).mockResolvedValue(backupPrinter as never);
    vi.mocked(api.getPrinterStatus).mockResolvedValue(maskedStatus as never);
  });

  it('says nothing for a slot without a spool', async () => {
    vi.mocked(api.getAssignments).mockResolvedValue([]);
    renderNotice('0000FF');
    await waitFor(() => expect(api.getAssignments).toHaveBeenCalled());
    expect(screen.queryByTestId('configure-slot-notice')).toBeNull();
  });

  it('names the spool and says it stays assigned', async () => {
    renderNotice('0066FF');
    expect(await screen.findByText(/A spool is assigned to this slot: Jayo PETG/)).toBeInTheDocument();
    expect(screen.getByText(/It stays assigned/)).toBeInTheDocument();
    expect(screen.queryByText(/is not the spool's colour/)).toBeNull();
  });

  it('offers the spool colour when another one is picked', async () => {
    const onUse = renderNotice('0000FF');
    expect(await screen.findByText(/\(#0000FF\) is not the spool's colour \(#0066FF\)/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Use the spool's colour/ }));
    expect(onUse).toHaveBeenCalledWith('0066FF');
  });

  it('explains backup compatibility on a masked slot, what configuring loses and how to undo it', async () => {
    renderNotice('000000');
    expect(await screen.findByText('AMS backup compatibility is on for this printer')).toBeInTheDocument();
    expect(screen.getByText(/Generic profile of its material and one shared colour/)).toBeInTheDocument();
    expect(screen.getByText('#000000')).toBeInTheDocument();
    expect(screen.getByText(/leaves its backup group/)).toBeInTheDocument();
    expect(screen.getByText(/goes back into the group/)).toBeInTheDocument();
    expect(screen.getByText(/turn off “AMS Backup compatibility emulation”/)).toBeInTheDocument();
  });

  it('does not talk about backup on a slot the mode does not mask', async () => {
    vi.mocked(api.getPrinterStatus).mockResolvedValue({
      ams: [{ id: 0, tray: [{ id: 3, tray_type: 'PETG', tray_color: '0066FFFF', tray_info_idx: 'P11059e1', actual: null }] }],
    } as never);
    renderNotice('0066FF');
    expect(await screen.findByText(/It stays assigned/)).toBeInTheDocument();
    expect(screen.queryByText('AMS backup compatibility is on for this printer')).toBeNull();
  });
});
