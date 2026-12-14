/**
 * The Assign Spool search box takes focus when the dialog opens (N26, upstream #3093).
 *
 * Searching is what the dialog is usually opened for, so it should not take a
 * click into the box first. Only with a fine pointer (mouse, trackpad): on a
 * touch screen focusing it would pop the on-screen keyboard unasked. The modal
 * shell focuses its panel on open; that must not take the focus back.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import { render } from '../utils';
import { AssignSpoolModal } from '../../components/AssignSpoolModal';
import { api } from '../../api/client';

vi.mock('../../api/client', () => ({
  setAuthToken: vi.fn(),
  getAuthToken: vi.fn(() => 'test-admin-token'),
  api: {
    getCurrentUser: vi.fn().mockResolvedValue({ id: 1, username: 'admin', is_admin: true, permissions: [] }),
    getSpools: vi.fn(),
    getSpoolPicker: vi.fn(),
    getSpool: vi.fn(),
    getAssignments: vi.fn().mockResolvedValue([]),
    assignSpool: vi.fn(),
    getSettings: vi.fn().mockResolvedValue({}),
    getUiPreferences: vi.fn().mockResolvedValue({}),
    getAuthStatus: vi.fn().mockResolvedValue({ auth_enabled: false }),
    getReplacementWindow: vi.fn().mockResolvedValue({ mode: 'none', pause_layer: null }),
    getSpoolmanInventorySpools: vi.fn().mockResolvedValue([]),
    getSpoolmanSlotAssignments: vi.fn().mockResolvedValue([]),
    assignSpoolmanSlot: vi.fn(),
  },
}));

const props = {
  isOpen: true,
  onClose: vi.fn(),
  printerId: 1,
  amsId: 0,
  trayId: 0,
  trayInfo: { type: 'PLA', color: 'FF0000', location: 'AMS 1 - Slot 1' },
};

const originalMatchMedia = window.matchMedia;

/** Reports a fine primary pointer when `fine` is true, a coarse (touch) one otherwise. */
function stubPointer(fine: boolean) {
  window.matchMedia = ((query: string) =>
    ({
      matches: query === '(pointer: fine)' ? fine : false,
      media: query,
      onchange: null,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      addListener: vi.fn(),
      removeListener: vi.fn(),
      dispatchEvent: vi.fn(),
    }) as unknown as MediaQueryList) as typeof window.matchMedia;
}

const empty = { items: [], meta: { total: 0, current_page: 1, per_page: 50, last_page: 1 }, miss: null };

describe('AssignSpoolModal search focus', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.getSpools).mockResolvedValue([]);
    vi.mocked(api.getSpoolPicker).mockResolvedValue(empty as never);
  });

  afterEach(() => {
    window.matchMedia = originalMatchMedia;
  });

  it('focuses the search box on open with a mouse or trackpad', async () => {
    stubPointer(true);
    render(<AssignSpoolModal {...props} />);
    await waitFor(() => expect(screen.getByPlaceholderText(/search/i)).toHaveFocus());
  });

  it('gives focus back to what opened it when it closes', async () => {
    stubPointer(true);
    const opener = document.createElement('button');
    document.body.appendChild(opener);
    opener.focus();
    const { rerender } = render(<AssignSpoolModal {...props} />);
    await waitFor(() => expect(screen.getByPlaceholderText(/search/i)).toHaveFocus());
    rerender(<AssignSpoolModal {...props} isOpen={false} />);
    await waitFor(() => expect(opener).toHaveFocus());
    opener.remove();
  });

  it('leaves the search box unfocused on a touch screen', async () => {
    stubPointer(false);
    render(<AssignSpoolModal {...props} />);
    const box = screen.getByPlaceholderText(/search/i);
    await waitFor(() => expect(screen.getByRole('dialog')).toHaveFocus());
    expect(box).not.toHaveFocus();
  });
});
