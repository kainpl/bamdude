/**
 * Settings → Printing → Label printers.
 *
 * ⚠️ The one behaviour worth pinning here is that a device arrives switched
 * off. Everything else on this screen is display; that one is a decision about
 * whether a machine in another room may receive our labels.
 */
import { describe, expect, it, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { LabelDevicesSettings } from '../../components/settings/LabelDevicesSettings';
import { api, type LabelDevice } from '../../api/client';

vi.mock('../../contexts/ToastContext', () => ({
  useToast: () => ({ showToast: vi.fn() }),
}));

vi.mock('react-i18next', () => ({
  // The key itself is the label, so an assertion names the key rather than a
  // translation that could be reworded without breaking anything.
  useTranslation: () => ({ t: (key: string) => key }),
}));

function device(overrides: Partial<LabelDevice> = {}): LabelDevice {
  return {
    id: 1,
    installation_id: '11111111-2222-3333-4444-555555555555',
    driver: 'niimbot',
    model: 'B1',
    protocol_version: 3,
    transport: 'serial',
    address: 'COM6',
    name: null,
    enabled: false,
    density: 3,
    app_version: '0.1.0',
    last_seen_at: null,
    cassette_barcode: null,
    cassette_width_mm: null,
    cassette_height_mm: null,
    fitting_design_ids: null,
    paper_state: 1,
    power_level: 3,
    printer_reachable: true,
    queued: 0,
    dots_per_mm: 8,
    media: null,
    network: false,
    ...overrides,
  };
}

/** A Brother QL on the network: adopted when added, its address seen by a manager. */
function networkPrinter(overrides: Partial<LabelDevice> = {}): LabelDevice {
  return device({
    id: 2,
    installation_id: 'net:0000',
    driver: 'brother_ql',
    model: 'QL-820NWB',
    protocol_version: null,
    transport: 'network',
    address: '192.168.1.40:9100',
    name: 'Shelf printer',
    enabled: true,
    app_version: null,
    paper_state: null,
    power_level: null,
    printer_reachable: false,
    dots_per_mm: 300 / 25.4,
    media: '62',
    network: true,
    ...overrides,
  });
}

const OPTIONS = {
  models: ['QL-600', 'QL-800', 'QL-810W', 'QL-820NWB'],
  media: [
    { id: '62', die_cut: false, tape_mm: 62, length_mm: null, printable_width_mm: 58.9, printable_length_mm: null },
    { id: '62x29', die_cut: true, tape_mm: 62, length_mm: 29, printable_width_mm: 58.9, printable_length_mm: 22.9 },
  ],
  default_port: 9100,
};

function renderPanel() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <LabelDevicesSettings />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.restoreAllMocks();
  vi.spyOn(api, 'getLabelCassettes').mockResolvedValue([]);
  vi.spyOn(api, 'getLabelJobs').mockResolvedValue([]);
  vi.spyOn(api, 'getLabelNetworkOptions').mockResolvedValue(OPTIONS);
});

describe('LabelDevicesSettings', () => {
  it('asks nothing about devices while the subsystem is off', async () => {
    vi.spyOn(api, 'getUiPreferences').mockResolvedValue({ device_labels_enabled: false } as never);
    const devices = vi.spyOn(api, 'getLabelDevices').mockResolvedValue([]);

    renderPanel();

    await screen.findByText('labelDevices.offHint');
    // A farm with no bridge should not be asking a question whose answer is
    // always the same empty list.
    expect(devices).not.toHaveBeenCalled();
  });

  it('lists a device that has introduced itself as waiting for approval', async () => {
    vi.spyOn(api, 'getUiPreferences').mockResolvedValue({ device_labels_enabled: true } as never);
    vi.spyOn(api, 'getLabelDevices').mockResolvedValue([device()]);

    renderPanel();

    await screen.findByText('labelDevices.waitingHeading');
    expect(screen.getByText('labelDevices.enable')).toBeInTheDocument();
    expect(screen.queryByText('labelDevices.disable')).not.toBeInTheDocument();
  });

  it('shows the installation id, which is how somebody matches the machine', async () => {
    vi.spyOn(api, 'getUiPreferences').mockResolvedValue({ device_labels_enabled: true } as never);
    vi.spyOn(api, 'getLabelDevices').mockResolvedValue([device()]);

    renderPanel();

    await screen.findByText('11111111-2222-3333-4444-555555555555');
  });

  it('adopting a device is an explicit act, not a side effect of it appearing', async () => {
    vi.spyOn(api, 'getUiPreferences').mockResolvedValue({ device_labels_enabled: true } as never);
    vi.spyOn(api, 'getLabelDevices').mockResolvedValue([device()]);
    const update = vi.spyOn(api, 'updateLabelDevice').mockResolvedValue(device({ enabled: true }));

    renderPanel();
    await userEvent.click(await screen.findByText('labelDevices.enable'));

    await waitFor(() => expect(update).toHaveBeenCalledWith(1, { enabled: true }));
  });

  it('separates a bridge that answers from a printer that answers', async () => {
    // ⚠️ Two different failures with two different fixes: the desktop process
    // can be up while the USB cable is out, and only one of those is the
    // operator's to fix here.
    vi.spyOn(api, 'getUiPreferences').mockResolvedValue({ device_labels_enabled: true } as never);
    vi.spyOn(api, 'getLabelDevices').mockResolvedValue([
      device({ enabled: true, printer_reachable: false }),
    ]);

    renderPanel();

    await screen.findByText(/labelDevices\.printerUnreachable/);
  });

  it('says a cassette size is unknown rather than inventing one', async () => {
    vi.spyOn(api, 'getUiPreferences').mockResolvedValue({ device_labels_enabled: true } as never);
    vi.spyOn(api, 'getLabelDevices').mockResolvedValue([
      device({ enabled: true, cassette_barcode: '6972842748577' }),
    ]);

    const { container } = renderPanel();

    // The line is built from two nodes, so it is the rendered text that has to
    // carry the claim — findByText only ever sees one element at a time.
    await waitFor(() =>
      expect(container.textContent).toContain('labelDevices.cassetteUnknown'),
    );
  });

  it('offers a loaded barcode nobody has taught yet', async () => {
    // It is exactly what is blocking that printer from being used.
    vi.spyOn(api, 'getUiPreferences').mockResolvedValue({ device_labels_enabled: true } as never);
    vi.spyOn(api, 'getLabelDevices').mockResolvedValue([
      device({ enabled: true, cassette_barcode: '6972842748577' }),
    ]);

    renderPanel();

    await screen.findByText(/labelDevices\.cassetteUnknownLoaded/);
  });
});

describe('a label printer on the network (upstream #3612)', () => {
  it('is never listed as a bridge waiting for approval', async () => {
    vi.spyOn(api, 'getUiPreferences').mockResolvedValue({ device_labels_enabled: true } as never);
    vi.spyOn(api, 'getLabelDevices').mockResolvedValue([networkPrinter({ enabled: false })]);

    renderPanel();

    await screen.findByText('labelDevices.network.heading');
    await screen.findByText('Shelf printer');
    expect(screen.queryByText('labelDevices.waitingHeading')).not.toBeInTheDocument();
  });

  it('is added with its address, model and tape', async () => {
    vi.spyOn(api, 'getUiPreferences').mockResolvedValue({ device_labels_enabled: true } as never);
    vi.spyOn(api, 'getLabelDevices').mockResolvedValue([]);
    const create = vi.spyOn(api, 'createNetworkLabelDevice').mockResolvedValue(networkPrinter());

    renderPanel();
    const add = await screen.findByRole('button', { name: /labelDevices\.network\.add/ });
    await waitFor(() => expect(add).toBeEnabled());
    await userEvent.click(add);
    await userEvent.type(screen.getByPlaceholderText('labelDevices.network.addressPlaceholder'), '192.168.1.40');
    await userEvent.selectOptions(screen.getByRole('combobox', { name: /labelDevices\.network\.media/ }), '62x29');
    await userEvent.click(screen.getByRole('button', { name: /labelDevices\.network\.save/ }));

    // A model the operator did not touch is the networked QL most farms have.
    await waitFor(() =>
      expect(create).toHaveBeenCalledWith({ name: null, address: '192.168.1.40', model: 'QL-820NWB', media: '62x29' }),
    );
  });

  it('shows its model, tape and address, and prints a test label', async () => {
    vi.spyOn(api, 'getUiPreferences').mockResolvedValue({ device_labels_enabled: true } as never);
    vi.spyOn(api, 'getLabelDevices').mockResolvedValue([networkPrinter()]);
    const test = vi.spyOn(api, 'testLabelDevice').mockResolvedValue({ id: 1 } as never);

    const { container } = renderPanel();

    await screen.findByText('192.168.1.40:9100');
    expect(container.textContent).toContain('QL-820NWB · labelDevices.media.continuous');
    await userEvent.click(screen.getByRole('button', { name: /labelDevices\.network\.test/ }));
    await waitFor(() => expect(test).toHaveBeenCalledWith(2));
  });

  it('says nothing about being offline before a label was sent to it', async () => {
    // It is asked when a label goes out; a printer never asked is not offline.
    vi.spyOn(api, 'getUiPreferences').mockResolvedValue({ device_labels_enabled: true } as never);
    vi.spyOn(api, 'getLabelDevices').mockResolvedValue([networkPrinter({ last_seen_at: null })]);

    renderPanel();

    await screen.findByText('labelDevices.network.noAnswerYet');
    expect(screen.queryByText(/labelDevices\.printerUnreachable/)).not.toBeInTheDocument();
  });

  it('changes its tape in place', async () => {
    vi.spyOn(api, 'getUiPreferences').mockResolvedValue({ device_labels_enabled: true } as never);
    vi.spyOn(api, 'getLabelDevices').mockResolvedValue([networkPrinter()]);
    const update = vi.spyOn(api, 'updateLabelDevice').mockResolvedValue(networkPrinter({ media: '62x29' }));

    renderPanel();
    const edit = await screen.findByRole('button', { name: 'labelDevices.network.edit' });
    await waitFor(() => expect(edit).toBeEnabled());
    await userEvent.click(edit);
    await userEvent.selectOptions(screen.getByRole('combobox', { name: /labelDevices\.network\.media/ }), '62x29');
    await userEvent.click(screen.getByRole('button', { name: /labelDevices\.network\.save/ }));

    await waitFor(() =>
      expect(update).toHaveBeenCalledWith(2, {
        name: 'Shelf printer',
        address: '192.168.1.40:9100',
        model: 'QL-820NWB',
        media: '62x29',
      }),
    );
  });

  it('names what each recent job was printed for – a spool or an order (G04 · N30)', async () => {
    vi.spyOn(api, 'getUiPreferences').mockResolvedValue({ device_labels_enabled: true } as never);
    vi.spyOn(api, 'getLabelDevices').mockResolvedValue([networkPrinter()]);
    const job = { device_id: 2, template_id: 11, width_mm: 58, height_mm: 22, copies: 1, status: 'done', attempts: 1, error: null, claimed_at: null, created_at: null };
    vi.spyOn(api, 'getLabelJobs').mockResolvedValue([
      { ...job, id: 8, spool_id: null, project_id: 12 },
      { ...job, id: 7, spool_id: 3, project_id: null },
    ]);

    renderPanel();

    expect(await screen.findByText(/#8 .* labelDevices\.forOrder/)).toBeInTheDocument();
    expect(screen.getByText(/#7 .* labelDevices\.forSpool/)).toBeInTheDocument();
    expect(screen.queryByText(/#7 .* labelDevices\.forOrder/)).not.toBeInTheDocument();
  });
});
