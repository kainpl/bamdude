/**
 * Tests for the VirtualPrinterCard component.
 *
 * Tests the auto-dispatch toggle behavior:
 * - Visibility based on mode (print_queue only)
 * - Default state (on)
 * - API mutation on toggle click
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { render } from '../utils';
import { VirtualPrinterCard } from '../../components/VirtualPrinterCard';
import { VirtualPrinterAddDialog } from '../../components/VirtualPrinterAddDialog';
import type { VirtualPrinterConfig } from '../../api/client';

// Mock the API client
vi.mock('../../api/client', () => ({
  setAuthToken: vi.fn(),
  getAuthToken: vi.fn(() => 'test-admin-token'),
  multiVirtualPrinterApi: {
    create: vi.fn().mockResolvedValue({}),
    update: vi.fn().mockResolvedValue({}),
    remove: vi.fn().mockResolvedValue({}),
  },
  api: {
    getUiPreferences: vi.fn().mockResolvedValue({}),
    updateUiPreferences: vi.fn().mockResolvedValue({}),
    getSettings: vi.fn().mockResolvedValue({}),
    getPrinters: vi.fn().mockResolvedValue([]),
    getModelCompatibility: vi.fn().mockResolvedValue({ models: {} }),
    getLibraryFolders: vi.fn().mockResolvedValue([]),
    getNetworkInterfaces: vi.fn().mockResolvedValue({ interfaces: [] }),
  },
}));

import { api, multiVirtualPrinterApi } from '../../api/client';

const models: Record<string, string> = {
  'BL-P001': 'X1C',
  'C12': 'P1S',
};

const createMockPrinter = (overrides: Partial<VirtualPrinterConfig> = {}): VirtualPrinterConfig => ({
  id: 1,
  name: 'Test VP',
  enabled: false,
  mode: 'file_manager',
  save_ams_mapping: false,
  send_to_library: false,
  model: 'BL-P001',
  model_name: 'X1C',
  nozzle_diameter: '0.4',
  nozzle_flow: 'standard',
  access_code_set: false,
  serial: '00M00A391800001',
  target_printer_id: null,
  target_folder_id: null,
  auto_dispatch: true,
  queue_force_color_match: false,
  gcode_injection: false,
  bind_ip: null,
  remote_interface_ip: null,
  tailscale_disabled: true,
  position: 0,
  status: { running: false, pending_files: 0 },
  ...overrides,
});

describe('VirtualPrinter nozzle configuration', () => {
  it('shows an unproven retirement instead of a running update', () => {
    render(<VirtualPrinterCard defaultExpanded printer={createMockPrinter({ status: {
      running: false, pending_files: 1, runtime_state: 'stopping', runtime_proven: false,
    } })} models={models} />);
    expect(screen.getByText('Stop not yet confirmed')).toBeInTheDocument();
  });

  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(multiVirtualPrinterApi.update).mockResolvedValue(createMockPrinter());
  });

  it('saves a selected diameter and flow separately on an unbound VP', async () => {
    const user = userEvent.setup();
    render(<VirtualPrinterCard defaultExpanded printer={createMockPrinter()} models={models} />);
    await user.selectOptions(screen.getByLabelText('Nozzle diameter'), '0.6');
    await waitFor(() => expect(multiVirtualPrinterApi.update).toHaveBeenCalledWith(1, { nozzle_diameter: '0.6' }));
    await user.selectOptions(screen.getByLabelText('Flow type'), 'e3d_high_flow');
    await waitFor(() => expect(multiVirtualPrinterApi.update).toHaveBeenCalledWith(1, { nozzle_flow: 'e3d_high_flow' }));
    expect(screen.getByText(/Source review of BambuStudio 2\.8\.2\.61 and OrcaSlicer 2\.4\.2/)).toBeInTheDocument();
    expect(screen.getByText(/without displaying or checking flow; live Send verification is pending/)).toBeInTheDocument();
  });

  it('restores the saved value after a failed save', async () => {
    vi.mocked(multiVirtualPrinterApi.update).mockRejectedValueOnce(new Error('Synthetic save failure'));
    const user = userEvent.setup();
    render(<VirtualPrinterCard defaultExpanded printer={createMockPrinter()} models={models} />);
    await user.selectOptions(screen.getByLabelText('Nozzle diameter'), '0.6');
    await waitFor(() => expect(screen.getByText('Synthetic save failure')).toBeInTheDocument());
    expect(screen.getByLabelText('Nozzle diameter')).toHaveValue('0.4');
  });

  it.each(['file_manager', 'auto_queue', 'proxy'] as const)('offers Unbind for a hidden target in %s', async (mode) => {
    const user = userEvent.setup();
    render(<VirtualPrinterCard defaultExpanded printer={createMockPrinter({ mode, target_printer_id: 12 })} models={models} />);
    expect(screen.getByText('Nozzle parameters come from #12.')).toBeInTheDocument();
    expect(screen.queryByLabelText('Nozzle diameter')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Unbind printer' }));
    expect(multiVirtualPrinterApi.update).toHaveBeenCalledWith(1, { clear_target_printer: true });
  });

  it('makes fixed-queue unbinding valid by turning off its auto-dispatch', async () => {
    const user = userEvent.setup();
    render(<VirtualPrinterCard defaultExpanded printer={createMockPrinter({ mode: 'print_queue', target_printer_id: 12 })} models={models} />);
    expect(screen.getByText(/Unbinding also turns off auto-dispatch/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Unbind printer' }));
    expect(multiVirtualPrinterApi.update).toHaveBeenCalledWith(1, { clear_target_printer: true, auto_dispatch: false });
  });

  it('keeps a target while switching to auto-select', async () => {
    const user = userEvent.setup();
    render(<VirtualPrinterCard defaultExpanded printer={createMockPrinter({ mode: 'print_queue', target_printer_id: 12 })} models={models} />);
    const title = screen.getByText('Auto-select printer');
    await user.click(title.closest('.flex.items-center.justify-between')!.querySelector('button')!);
    expect(multiVirtualPrinterApi.update).toHaveBeenCalledWith(1, { mode: 'auto_queue' });
    expect(multiVirtualPrinterApi.update).not.toHaveBeenCalledWith(1, expect.objectContaining({ clear_target_printer: true }));
  });

  it('labels the main nozzle on a dual model', () => {
    render(<VirtualPrinterCard defaultExpanded printer={createMockPrinter({ model: 'O1D' })} models={{ O1D: 'H2D' }} />);
    expect(screen.getByText('Main (right) nozzle')).toBeInTheDocument();
  });

  it('includes the chosen pair when creating a VP', async () => {
    const user = userEvent.setup();
    render(<VirtualPrinterAddDialog onClose={vi.fn()} />);
    await user.selectOptions(screen.getByLabelText('Nozzle diameter'), '0.6');
    await user.selectOptions(screen.getByLabelText('Flow type'), 'high_flow');
    await user.click(screen.getByRole('button', { name: /Create/ }));
    expect(multiVirtualPrinterApi.create).toHaveBeenCalledWith(expect.objectContaining({ nozzle_diameter: '0.6', nozzle_flow: 'high_flow' }));
  });
});

describe('VirtualPrinterCard - auto-dispatch toggle', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(multiVirtualPrinterApi.update).mockResolvedValue(createMockPrinter());
  });

  it('renders auto-dispatch toggle when mode is print_queue', async () => {
    const printer = createMockPrinter({ mode: 'print_queue' });
    render(<VirtualPrinterCard defaultExpanded printer={printer} models={models} />);

    await waitFor(() => {
      expect(screen.getByText('Auto-dispatch')).toBeInTheDocument();
    });
  });

  it('does not render auto-dispatch toggle when mode is immediate', async () => {
    const printer = createMockPrinter({ mode: 'file_manager' });
    render(<VirtualPrinterCard defaultExpanded printer={printer} models={models} />);

    // Wait for the card to render fully (check for something that should be there)
    await waitFor(() => {
      expect(screen.getByText('Test VP')).toBeInTheDocument();
    });

    expect(screen.queryByText('Auto-dispatch')).not.toBeInTheDocument();
  });

  it('does not render auto-dispatch toggle when mode is proxy', async () => {
    const printer = createMockPrinter({ mode: 'proxy' });
    render(<VirtualPrinterCard defaultExpanded printer={printer} models={models} />);

    await waitFor(() => {
      expect(screen.getByText('Test VP')).toBeInTheDocument();
    });

    expect(screen.queryByText('Auto-dispatch')).not.toBeInTheDocument();
  });

  it('auto-dispatch toggle defaults to on', async () => {
    const printer = createMockPrinter({ mode: 'print_queue', auto_dispatch: true });
    render(<VirtualPrinterCard defaultExpanded printer={printer} models={models} />);

    await waitFor(() => {
      expect(screen.getByText('Auto-dispatch')).toBeInTheDocument();
    });

    // The auto-dispatch section container has the toggle button as a sibling of the text div
    const title = screen.getByText('Auto-dispatch');
    const section = title.closest('.flex.items-center.justify-between');
    expect(section).toBeTruthy();
    const toggleButton = section!.querySelector('button');
    expect(toggleButton).toBeTruthy();
    expect(toggleButton!.className).toContain('bg-bambu-green');
  });

  it('clicking auto-dispatch toggle calls update API', async () => {
    const user = userEvent.setup();
    const printer = createMockPrinter({ mode: 'print_queue', auto_dispatch: true });
    vi.mocked(multiVirtualPrinterApi.update).mockResolvedValue(
      createMockPrinter({ mode: 'print_queue', auto_dispatch: false })
    );

    render(<VirtualPrinterCard defaultExpanded printer={printer} models={models} />);

    await waitFor(() => {
      expect(screen.getByText('Auto-dispatch')).toBeInTheDocument();
    });

    // Find the auto-dispatch toggle via the section container
    const title = screen.getByText('Auto-dispatch');
    const section = title.closest('.flex.items-center.justify-between');
    expect(section).toBeTruthy();
    const toggleButton = section!.querySelector('button');
    expect(toggleButton).toBeTruthy();

    await user.click(toggleButton!);

    await waitFor(() => {
      expect(multiVirtualPrinterApi.update).toHaveBeenCalledWith(1, { auto_dispatch: false });
    });
  });
});

describe('VirtualPrinterCard - collapsed header layout', () => {
  beforeEach(() => vi.clearAllMocks());

  /** The metadata group: name, mode, model, target, and the two addresses. */
  function metadataGroup(container: HTMLElement): HTMLElement {
    return container.querySelector('.flex-wrap') as HTMLElement;
  }

  it('lets the metadata wrap instead of widening the row', async () => {
    // ⚠️ Every item in this row used to be flex-shrink-0, so nothing could
    // give and the row was as wide as its contents — which Card does not clip,
    // so the last address and the enable toggle painted outside the border.
    const printer = createMockPrinter({
      name: 'Printer at 192.168.10.240',
      bind_ip: '192.168.10.5',
      remote_interface_ip: '192.168.20.5',
    });
    const { container } = render(<VirtualPrinterCard printer={printer} models={models} />);

    await waitFor(() => expect(screen.getByText('192.168.20.5')).toBeInTheDocument());

    const group = metadataGroup(container);
    expect(group).not.toBeNull();
    expect(group.className).toContain('flex-1');
    // ⚠️ min-w-0 is what makes `truncate` able to engage at all: a flex item
    // defaults to min-width:auto and cannot shrink below its own text.
    expect(group.className).toContain('min-w-0');
  });

  it('keeps both addresses rather than truncating one away', async () => {
    // These are the values an operator opened this page to check, so hiding
    // one behind an ellipsis would trade the bug for a quieter one.
    const printer = createMockPrinter({
      bind_ip: '192.168.10.5',
      remote_interface_ip: '192.168.20.5',
    });
    render(<VirtualPrinterCard printer={printer} models={models} />);

    await waitFor(() => expect(screen.getByText('192.168.10.5')).toBeInTheDocument());
    expect(screen.getByText('192.168.20.5')).toBeInTheDocument();
  });
});

describe('VirtualPrinterCard - starts collapsed', () => {
  beforeEach(() => vi.clearAllMocks());

  it('shows only its header until opened', async () => {
    const user = userEvent.setup();
    render(<VirtualPrinterCard printer={createMockPrinter({ mode: 'print_queue' })} models={models} />);

    expect(screen.getByText('Test VP')).toBeInTheDocument();
    expect(screen.queryByText('Auto-dispatch')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Expand' }));
    expect(screen.getByText('Auto-dispatch')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Collapse' })).toHaveAttribute('aria-expanded', 'true');
  });
});

describe('VirtualPrinterCard - a queue VP without a target', () => {
  const target = {
    id: 12, name: 'Shelf X1C', model: 'X1C', ip_address: '192.0.2.12', serial_number: '00M09A000000012',
    access_code: 'ABCD1234',
  };

  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(multiVirtualPrinterApi.update).mockResolvedValue(createMockPrinter());
    vi.mocked(api.getPrinters).mockResolvedValue([target] as never);
  });

  it('offers any available printer of its model first, and says where jobs go', async () => {
    render(<VirtualPrinterCard defaultExpanded printer={createMockPrinter({ mode: 'print_queue', auto_dispatch: false })} models={models} />);

    expect(await screen.findByRole('option', { name: 'Any available X1C' })).toBeInTheDocument();
    expect(screen.getByTestId('vp-target-queue-hint')).toHaveTextContent(/least busy online printer that fits it/);
  });

  it('clears the target from that first entry, turning off auto-dispatch with it', async () => {
    const user = userEvent.setup();
    render(<VirtualPrinterCard defaultExpanded printer={createMockPrinter({ mode: 'print_queue', target_printer_id: 12 })} models={models} />);
    const option = await screen.findByRole('option', { name: 'Shelf X1C (192.0.2.12)' });
    const select = option.closest('select')!;
    await waitFor(() => expect(select).toHaveValue('12'));
    expect(screen.getByTestId('vp-target-queue-hint')).toHaveTextContent(/Jobs go to this printer while it is online/);

    await user.selectOptions(select, '');

    expect(multiVirtualPrinterApi.update).toHaveBeenCalledWith(1, { clear_target_printer: true, auto_dispatch: false });
  });

  it('keeps a prompt in proxy mode, which needs a printer', async () => {
    render(<VirtualPrinterCard defaultExpanded printer={createMockPrinter({ mode: 'proxy' })} models={models} />);

    expect(await screen.findByRole('option', { name: 'Select a printer...' })).toBeInTheDocument();
    expect(screen.queryByRole('option', { name: /Any available/ })).not.toBeInTheDocument();
    expect(screen.queryByTestId('vp-target-queue-hint')).not.toBeInTheDocument();
  });
});

describe('VirtualPrinterCard - an H2C is told apart by its serial', () => {
  const h2cModels = { O1C: 'H2C', O1C2: 'H2C', 'BL-P001': 'X1C' };
  const prefixes = { O1C: '094', O1C2: '31B', 'BL-P001': '00M' };

  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(multiVirtualPrinterApi.update).mockResolvedValue(createMockPrinter());
  });

  it('names each code by its serial family and says where to read the serial', () => {
    render(
      <VirtualPrinterCard defaultExpanded printer={createMockPrinter({ model: 'O1C2', model_name: 'H2C' })}
        models={h2cModels} modelSerialPrefixes={prefixes} />,
    );

    expect(screen.getByRole('option', { name: 'H2C (O1C2, serial 31B…)' })).toBeInTheDocument();
    expect(screen.getByRole('option', { name: 'H2C (O1C, serial 094…)' })).toBeInTheDocument();
    expect(screen.getByRole('option', { name: 'X1C (BL-P001)' })).toBeInTheDocument();
    expect(screen.getByTestId('vp-model-same-name-hint')).toBeInTheDocument();
  });

  it('takes the code of the picked printer from its serial', async () => {
    const user = userEvent.setup();
    vi.mocked(api.getPrinters).mockResolvedValue([
      { id: 21, name: 'Older H2C', model: 'H2C', ip_address: '192.0.2.21', serial_number: '0948BB540200427', access_code: 'ABCD1234' },
    ] as never);
    render(
      <VirtualPrinterCard defaultExpanded printer={createMockPrinter({ mode: 'print_queue', model: 'O1C2', model_name: 'H2C' })}
        models={h2cModels} modelSerialPrefixes={prefixes} />,
    );
    const option = await screen.findByRole('option', { name: 'Older H2C (192.0.2.21)' });

    await user.selectOptions(option.closest('select')!, '21');

    expect(multiVirtualPrinterApi.update).toHaveBeenCalledWith(1, { target_printer_id: 21, model: 'O1C' });
  });
});

describe('VirtualPrinterCard «Send» goes to the library', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(multiVirtualPrinterApi.update).mockResolvedValue(createMockPrinter());
  });

  it.each(['print_queue', 'auto_queue'] as const)('offers it in the queue mode %s and saves the switch', async (mode) => {
    const user = userEvent.setup();
    render(<VirtualPrinterCard defaultExpanded printer={createMockPrinter({ mode, send_to_library: true })} models={models} />);

    const toggle = await screen.findByRole('switch', { name: '“Send” saves to the library only' });
    expect(toggle).toHaveAttribute('aria-checked', 'true');
    await user.click(toggle);

    expect(multiVirtualPrinterApi.update).toHaveBeenCalledWith(1, { send_to_library: false });
  });

  it.each(['file_manager', 'proxy'] as const)('is not offered in the mode %s', async (mode) => {
    render(<VirtualPrinterCard defaultExpanded printer={createMockPrinter({ mode, send_to_library: true })} models={models} />);

    await screen.findByText('Test VP');
    expect(screen.queryByRole('switch', { name: '“Send” saves to the library only' })).not.toBeInTheDocument();
  });
});
