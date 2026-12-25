/**
 * "+ Add to inventory" chooses its route from the Spoolman status — readable
 * with `inventory:read` — not from the settings cache: an operator without
 * `settings:read`, or a session in which nothing had loaded the settings yet,
 * read "no settings" as the built-in inventory and wrote a built-in spool and
 * slot row in Spoolman mode (review slots I-4). In the built-in inventory the
 * prompt can also link the tag to a spool already there (upstream #3658).
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { useUnknownTagPrompt } from '../../hooks/useUnknownTagPrompt';
import { api } from '../../api/client';

vi.mock('../../api/client', () => ({
  ApiError: class ApiError extends Error {
    status: number;
    code?: string;
    spoolId?: number;
    constructor(message: string, status: number, code?: string, spoolId?: number) {
      super(message);
      this.status = status;
      this.code = code;
      this.spoolId = spoolId;
    }
  },
  api: {
    getSpoolmanStatus: vi.fn(),
    createSpoolmanSpoolFromSlot: vi.fn().mockResolvedValue({}),
    createSpoolFromSlot: vi.fn().mockResolvedValue({}),
    linkTagToSpool: vi.fn().mockResolvedValue({}),
  },
}));

const showToast = vi.fn();
vi.mock('../../contexts/ToastContext', () => ({ useToast: () => ({ showToast }) }));
vi.mock('../../contexts/AuthContext', () => ({
  useAuth: () => ({ user: { id: 1 }, authEnabled: true, hasPermission: (p: string) => p.startsWith('inventory:') }),
}));
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));

const SLOT = { printer_id: 3, ams_id: 0, tray_id: 1 };
const TAG = { tag_uid: 'AABBCCDD11223344', tray_uuid: 'AABBCCDDEEFF4011AABBCCDDEEFF0011' };

function setup(seed?: (client: QueryClient) => void) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  seed?.(client);
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  return renderHook(() => useUnknownTagPrompt(), { wrapper });
}

function report(detail: Record<string, unknown> = {}) {
  window.dispatchEvent(new CustomEvent('unknown-tag', { detail: { ...SLOT, ...TAG, tray_type: 'PLA', ...detail } }));
}

async function promptAndConfirm(result: { current: ReturnType<typeof useUnknownTagPrompt> }) {
  act(() => report());
  await waitFor(() => expect(result.current.prompt).not.toBeNull());
  await waitFor(() => expect(result.current.canAdd).toBe(true));
  act(() => result.current.confirm());
}

describe('useUnknownTagPrompt – which inventory the spool is added to', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('adds to Spoolman when the status says Spoolman is the inventory, with no settings loaded', async () => {
    vi.mocked(api.getSpoolmanStatus).mockResolvedValue({ enabled: true, connected: true } as never);
    const { result } = setup();

    await promptAndConfirm(result);

    await waitFor(() => expect(api.createSpoolmanSpoolFromSlot).toHaveBeenCalledWith(SLOT));
    expect(api.createSpoolFromSlot).not.toHaveBeenCalled();
  });

  it('still adds to Spoolman while it is enabled but unreachable', async () => {
    vi.mocked(api.getSpoolmanStatus).mockResolvedValue({ enabled: true, connected: false } as never);
    const { result } = setup();

    await promptAndConfirm(result);

    await waitFor(() => expect(api.createSpoolmanSpoolFromSlot).toHaveBeenCalled());
    expect(api.createSpoolFromSlot).not.toHaveBeenCalled();
  });

  it('adds to the built-in inventory when Spoolman is off, naming the tag it was shown', async () => {
    vi.mocked(api.getSpoolmanStatus).mockResolvedValue({ enabled: false, connected: false } as never);
    // A settings cache that disagrees is not what decides.
    const { result } = setup(client => client.setQueryData(['settings'], { spoolman_enabled: true }));

    await promptAndConfirm(result);

    await waitFor(() => expect(api.createSpoolFromSlot).toHaveBeenCalledWith({ ...SLOT, ...TAG }));
    expect(api.createSpoolmanSpoolFromSlot).not.toHaveBeenCalled();
  });

  it('adds nowhere when the status cannot be read, and says why', async () => {
    vi.mocked(api.getSpoolmanStatus).mockRejectedValue(new Error('offline'));
    const { result } = setup();

    await promptAndConfirm(result);

    await waitFor(() => expect(showToast).toHaveBeenCalledWith('offline', 'error'));
    expect(api.createSpoolFromSlot).not.toHaveBeenCalled();
    expect(api.createSpoolmanSpoolFromSlot).not.toHaveBeenCalled();
  });

  it('waits for the status before it adds', async () => {
    let answer!: (value: unknown) => void;
    vi.mocked(api.getSpoolmanStatus).mockImplementation(() => new Promise(resolve => { answer = resolve; }) as never);
    const { result } = setup();

    act(() => report());
    await waitFor(() => expect(result.current.prompt).not.toBeNull());
    act(() => result.current.confirm());
    expect(api.createSpoolFromSlot).not.toHaveBeenCalled();

    await act(async () => answer({ enabled: false, connected: false }));
    await waitFor(() => expect(result.current.canAdd).toBe(true));
    expect(result.current.canLink).toBe(true);
  });
});

describe('useUnknownTagPrompt – linking the tag (upstream #3658)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.getSpoolmanStatus).mockResolvedValue({ enabled: false, connected: false } as never);
  });

  it('links the tag to a picked spool and assigns the slot', async () => {
    const { result } = setup();

    act(() => report({ candidate_spool_ids: [61, 73] }));
    await waitFor(() => expect(result.current.prompt?.candidate_spool_ids).toEqual([61, 73]));
    await waitFor(() => expect(result.current.canLink).toBe(true));
    await act(async () => result.current.link(73));

    await waitFor(() =>
      expect(api.linkTagToSpool).toHaveBeenCalledWith(73, {
        ...TAG,
        tag_type: 'bambulab',
        data_origin: 'rfid_linked',
        ...SLOT,
      }),
    );
    await waitFor(() => expect(result.current.prompt).toBeNull());
  });

  it('asks again with the new candidates when the same slot reports them', async () => {
    const { result } = setup();

    act(() => report({ candidate_spool_ids: [61] }));
    await waitFor(() => expect(result.current.prompt?.candidate_spool_ids).toEqual([61]));
    act(() => report({ candidate_spool_ids: [61, 64] }));
    await waitFor(() => expect(result.current.prompt?.candidate_spool_ids).toEqual([61, 64]));
  });

  it("names a direct rack's external input as the printer does (upstream #3992)", async () => {
    const { result } = setup();

    act(() => report({ ams_id: 255, tray_id: 3 }));
    await waitFor(() => expect(result.current.prompt).not.toBeNull());
    expect(result.current.prompt).toMatchObject({ ams_label: 'printers.expectedSlot.external', slot_label: 'Ext-8' });
  });

  // The first two inputs share their stored index with every printer's holders: the model tells them apart.
  it.each([
    ['H3C', 0, 'Ext-2'],
    ['H3C', 1, 'Ext-1'],
    ['P3C', 1, 'Ext-1'],
    ['X1C', 0, ''],
    [null, 0, ''],
  ])('names input %s / %i as "%s"', async (model, tray_id, slot_label) => {
    const { result } = setup((client) => client.setQueryData(['printers'], [{ id: SLOT.printer_id, name: 'Rack', model }]));

    act(() => report({ ams_id: 255, tray_id }));
    await waitFor(() => expect(result.current.prompt).not.toBeNull());
    expect(result.current.prompt).toMatchObject({ ams_label: 'printers.expectedSlot.external', slot_label });
  });

  it('offers no built-in add or link for a slot with no tag', async () => {
    const { result } = setup();

    act(() => report({ tag_uid: '0000000000000000', tray_uuid: '0'.repeat(32) }));
    await waitFor(() => expect(result.current.prompt).not.toBeNull());
    await waitFor(() => expect(vi.mocked(api.getSpoolmanStatus)).toHaveBeenCalled());
    expect(result.current.canAdd).toBe(false);
    expect(result.current.canLink).toBe(false);
  });

  it('drops a question the slot no longer answers (409) and says so', async () => {
    const { ApiError } = await import('../../api/client');
    vi.mocked(api.linkTagToSpool).mockRejectedValueOnce(
      new (ApiError as unknown as new (m: string, s: number, c?: string) => Error)('The RFID tag in this slot has changed', 409, 'tag_changed'),
    );
    const { result } = setup();

    act(() => report());
    await waitFor(() => expect(result.current.canLink).toBe(true));
    await act(async () => result.current.link(64));

    await waitFor(() => expect(showToast).toHaveBeenCalledWith('The RFID tag in this slot has changed', 'error'));
    await waitFor(() => expect(result.current.prompt).toBeNull());
  });
});
