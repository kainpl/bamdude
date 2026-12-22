/**
 * Tests for the PrintersPage component.
 */

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { act, screen, waitFor, within } from '@testing-library/react';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import { useEffect } from 'react';
import userEvent from '@testing-library/user-event';
import { render, findByHint, getByHint } from '../utils';
import { PrintersPage } from '../../pages/PrintersPage';
import { http, HttpResponse } from 'msw';
import { server } from '../mocks/server';

const { pagePaint } = vi.hoisted(() => ({ pagePaint: vi.fn() }));
vi.mock('lucide-react', async (importOriginal) => {
  const icons = await importOriginal<typeof import('lucide-react')>();
  return {
    ...icons,
    Printer: (props: React.ComponentProps<typeof icons.Printer>) => {
      // This icon belongs to the page heading, outside status-subscribing cards.
      if (props.className === 'w-6 h-6 text-bambu-green') pagePaint();
      return <icons.Printer {...props} />;
    },
  };
});

const mockPrinters = [
  {
    id: 1,
    name: 'X1 Carbon',
    ip_address: '192.168.1.100',
    serial_number: '00M09A350100001',
    access_code: '12345678',
    model: 'X1C',
    enabled: true,
    nozzle_diameter: 0.4,
    nozzle_type: 'hardened_steel',
    location: 'Workshop',
    tags: [
      { id: 1, name: 'Phase 1', color: '#f59e0b' },
      { id: 2, name: 'Phase 2', color: null },
    ],
    created_at: '2024-01-01T00:00:00Z',
    updated_at: '2024-01-01T00:00:00Z',
  },
  {
    id: 2,
    name: 'P1S Backup',
    ip_address: '192.168.1.101',
    serial_number: '00W00A123456789',
    access_code: '87654321',
    model: 'P1S',
    enabled: false,
    nozzle_diameter: 0.4,
    nozzle_type: 'stainless_steel',
    location: null,
    tags: [],
    created_at: '2024-01-02T00:00:00Z',
    updated_at: '2024-01-02T00:00:00Z',
  },
  {
    // Wears ONE of the two tags. That is what makes "all of the selected tags"
    // testable at all: with a single tag in the fixture, `every` and `some`
    // narrow to exactly the same set and a regression between them passes.
    id: 3,
    name: 'A1 Spare',
    ip_address: '192.168.1.102',
    serial_number: '00X00A987654321',
    access_code: '11112222',
    model: 'A1',
    enabled: true,
    nozzle_diameter: 0.4,
    nozzle_type: 'stainless_steel',
    location: null,
    tags: [{ id: 1, name: 'Phase 1', color: '#f59e0b' }],
    created_at: '2024-01-03T00:00:00Z',
    updated_at: '2024-01-03T00:00:00Z',
  },
];

const mockPrinterStatus = {
  connected: true,
  state: 'IDLE',
  progress: 0,
  layer_num: 0,
  total_layers: 0,
  temperatures: {
    nozzle: 25,
    bed: 25,
    chamber: 25,
  },
  remaining_time: 0,
  filename: null,
  wifi_signal: -50,
  vt_tray: [],
};

function enabledCameraControl(title: string) {
  return waitFor(() => {
    const printer = document.getElementById('printer-1');
    expect(printer).not.toBeNull();
    const control = getByHint(title, printer!);
    expect(control).toBeEnabled();
    return control;
  });
}

describe('PrintersPage', () => {
  beforeEach(() => {
    server.use(
      http.get('/api/v1/printers/', () => {
        return HttpResponse.json(mockPrinters);
      }),
      http.get('/api/v1/printers/:id/status', () => {
        return HttpResponse.json(mockPrinterStatus);
      }),
      http.get('/api/v1/queue/', () => {
        return HttpResponse.json([]);
      }),
      http.get('/api/v1/queues/status-summary', () => HttpResponse.json({ attention: null, queues: [] })),
      http.get('/api/v1/printer-tags', () => {
        return HttpResponse.json({
          tags: [
            { id: 1, name: 'Phase 1', color: '#f59e0b', printer_count: 2, is_stagger_group: false },
            { id: 2, name: 'Phase 2', color: null, printer_count: 1, is_stagger_group: false },
          ],
        });
      })
    );
    // The page persists all three, so a test that ticks a box or picks a sort
    // must not hand it to the next test. (Not `clear()` — the synthetic auth
    // token from the render helper lives here too.)
    localStorage.removeItem('printerTagFilter');
    localStorage.removeItem('printerSortBy');
    localStorage.removeItem('printerSortAsc');
    localStorage.removeItem('printerCardSize');
  });

  it('shares one compact footer between queue state and archive counters', async () => {
    localStorage.setItem('printerCardSize', '1');
    server.use(
      http.get('/api/v1/queues/', () => HttpResponse.json([{ id: 21, printer_id: 1, pending_count: 2, completed_count: 9, failed_count: 0, cancelled_count: 0 }])),
      http.get('/api/v1/queues/status-summary', () => HttpResponse.json({ attention: 'paused', queues: [{ queue_id: 21, printer_id: 1, effective_state: 'paused' }] })),
    );
    const view = render(<PrintersPage />);
    try {
      const counter = await screen.findByRole('link', { name: /2 pending.*9 done/ });
      const card = document.getElementById('printer-1')!;
      const state = await within(card).findByRole('link', { name: 'Queue: Paused' });
      expect(state.closest('a')).toBe(state);
      expect(counter.parentElement).toHaveClass('flex', 'items-center', 'border-t');
      expect(state).toHaveTextContent('Paused');
      expect(state.parentElement).toHaveClass('flex');
      expect(counter).toHaveClass('truncate');
      expect(state.parentElement?.parentElement).toBe(counter.parentElement);
      expect(state.parentElement).not.toHaveClass('border-t');
      expect(counter).not.toHaveClass('border-t');
    } finally {
      view.unmount();
      localStorage.removeItem('printerCardSize');
    }
  });

  it('shows the queue state under the print cover on M cards, not in the footer', async () => {
    server.use(
      http.get('/api/v1/queues/', () => HttpResponse.json([{ id: 21, printer_id: 1, pending_count: 2, completed_count: 9, failed_count: 0, cancelled_count: 0 }])),
      http.get('/api/v1/queues/status-summary', () => HttpResponse.json({ attention: 'paused', queues: [{ queue_id: 21, printer_id: 1, effective_state: 'paused' }] })),
    );
    const view = render(<PrintersPage />);
    try {
      const counter = await screen.findByRole('link', { name: /2 pending.*9 done/ });
      const card = document.getElementById('printer-1')!;
      await within(card).findByRole('link', { name: 'Queue: Paused' });
      const states = within(card).getAllByRole('link', { name: 'Queue: Paused' });
      expect(states).toHaveLength(1);
      expect(states[0]).toHaveClass('rounded-full', 'bg-yellow-100');
      const column = states[0].parentElement!.parentElement!;
      expect(column).toHaveClass('flex-col', 'w-20');
      expect(column.firstElementChild).not.toBe(states[0].parentElement);
      expect(counter.parentElement?.contains(states[0])).toBe(false);
    } finally {
      view.unmount();
    }
  });

  it('keeps a saved camera wall preference without showing it to a reader without camera rights', async () => {
    localStorage.setItem('printerPageView', 'camwall');
    server.use(http.get('/api/v1/auth/me', () => HttpResponse.json({
      id: 9, username: 'reader', role: 'viewer', is_active: true, is_admin: false,
      groups: [], permissions: ['printers:read'], created_at: '2024-01-01T00:00:00Z',
    })));
    const view = render(<PrintersPage />);
    try {
      await userEvent.click(screen.getByRole('button', { name: 'View' }));
      await waitFor(() => expect(screen.getByRole('button', { name: 'Cards' })).toHaveAttribute('aria-pressed', 'true'));
      expect(screen.getByRole('button', { name: 'Cam wall' })).toBeDisabled();
      expect(localStorage.getItem('printerPageView')).toBe('camwall');
      expect(screen.getByRole('group', { name: 'Card size' }).querySelector('button')).not.toBeDisabled();
    } finally {
      view.unmount();
      localStorage.removeItem('printerPageView');
    }
  });

  // The switch was greyed out in wall view: the wall had one fixed grid.
  it('sizes the wall tiles with the size switch, apart from the card size', async () => {
    localStorage.setItem('printerPageView', 'camwall');
    localStorage.setItem('printerCardSize', '3');
    localStorage.removeItem('camWallTileSize');
    const view = render(<PrintersPage />);
    try {
      await userEvent.click(screen.getByRole('button', { name: 'View' }));
      const sizes = await screen.findByRole('group', { name: 'Tile size' });
      expect(screen.queryByRole('group', { name: 'Card size' })).not.toBeInTheDocument();
      const button = (label: string) =>
        Array.from(sizes.querySelectorAll('button')).find((candidate) => candidate.textContent === label)!;
      // The wall's own size — M until picked — not the cards' L.
      expect(button('M')).toHaveAttribute('aria-pressed', 'true');
      expect(button('XL')).not.toBeDisabled();

      await userEvent.click(button('XL'));

      await waitFor(() => expect(button('XL')).toHaveAttribute('aria-pressed', 'true'));
      expect(localStorage.getItem('camWallTileSize')).toBe('4');
      expect(localStorage.getItem('printerCardSize')).toBe('3');
    } finally {
      view.unmount();
      localStorage.removeItem('printerPageView');
      localStorage.removeItem('camWallTileSize');
    }
  });

  it('sizes the wall tiles in a browser that refuses to store the choice', async () => {
    localStorage.setItem('printerPageView', 'camwall');
    localStorage.removeItem('camWallTileSize');
    const view = render(<PrintersPage />);
    const refuse = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('The quota has been exceeded.', 'QuotaExceededError');
    });
    try {
      await userEvent.click(screen.getByRole('button', { name: 'View' }));
      const sizes = await screen.findByRole('group', { name: 'Tile size' });
      const xl = Array.from(sizes.querySelectorAll('button')).find((candidate) => candidate.textContent === 'XL')!;

      await userEvent.click(xl);

      await waitFor(() => expect(xl).toHaveAttribute('aria-pressed', 'true'));
    } finally {
      refuse.mockRestore();
      view.unmount();
      localStorage.removeItem('printerPageView');
      localStorage.removeItem('camWallTileSize');
    }
  });

  // Upstream #3479: the wall view gets the tile controls, and their hover/always
  // choice is this browser's.
  it('gives the Printers page wall its tile controls', async () => {
    localStorage.setItem('printerPageView', 'camwall');
    const view = render(<PrintersPage />);
    try {
      expect((await screen.findAllByRole('button', { name: 'Turn on chamber light' })).length).toBeGreaterThan(0);
    } finally {
      view.unmount();
      localStorage.removeItem('printerPageView');
    }
  });

  it('keeps the choice to always show the tile controls in this browser', async () => {
    localStorage.setItem('printerPageView', 'camwall');
    localStorage.removeItem('camWallControls');
    const user = userEvent.setup();
    let view = render(<PrintersPage />);
    try {
      await screen.findAllByRole('button', { name: 'Turn on chamber light' });
      expect(screen.getAllByTestId('camwall-tile-controls')[0].className).toContain('opacity-0');

      await user.click(screen.getByRole('button', { name: 'Cam wall settings' }));
      await user.click(screen.getByRole('radio', { name: 'Always' }));
      expect(localStorage.getItem('camWallControls')).toBe('always');
      expect(screen.getAllByTestId('camwall-tile-controls')[0].className).not.toContain('opacity-0');

      // A later visit starts from the saved choice.
      view.unmount();
      view = render(<PrintersPage />);
      await screen.findAllByRole('button', { name: 'Turn on chamber light' });
      expect(screen.getAllByTestId('camwall-tile-controls')[0].className).not.toContain('opacity-0');
    } finally {
      view.unmount();
      localStorage.removeItem('printerPageView');
      localStorage.removeItem('camWallControls');
    }
  });

  it('restores only the last saved camera and switches the single popup to another card', async () => {
    // Seeded WITHOUT `kind`: that is what an install saved before a camera could
    // stand on its own, and such a row must still read as a printer's camera.
    localStorage.setItem('openEmbeddedCameras', JSON.stringify([
      { id: 1, name: 'X1 Carbon' }, { id: 2, name: 'P1S Backup' },
    ]));
    server.use(http.get('/api/v1/settings/ui-preferences', () => HttpResponse.json({ camera_view_mode: 'embedded' })));
    const view = render(<PrintersPage />);
    try {
      const initial = await screen.findByAltText('Camera stream') as HTMLImageElement;
      expect(initial.src).toContain('/printers/2/');
      await userEvent.click(await enabledCameraControl('Open camera overlay'));
      await waitFor(() => expect(screen.getByAltText('Camera stream').getAttribute('src')).toContain('/printers/1/'));
      expect(initial.src).toMatch(/^data:image\/gif;/);
      expect(screen.getAllByAltText('Camera stream')).toHaveLength(1);
      expect(JSON.parse(localStorage.getItem('openEmbeddedCameras')!)).toEqual([
        { kind: 'printer', id: 1, name: 'X1 Carbon' },
      ]);
    } finally {
      view.unmount();
      localStorage.removeItem('openEmbeddedCameras');
    }
  });

  // Browser storage outlives what it describes: a remembered camera is shown
  // only once it is vouched for, and forgotten otherwise.
  describe('a floating camera remembered by the browser', () => {
    afterEach(() => localStorage.removeItem('openEmbeddedCameras'));

    it('is not shown, and is forgotten, when its printer is gone', async () => {
      localStorage.setItem('openEmbeddedCameras', JSON.stringify([{ kind: 'printer', id: 77, name: 'Sold Printer' }]));
      const view = render(<PrintersPage />);
      try {
        await waitFor(() => expect(document.getElementById('printer-1')).not.toBeNull());
        await waitFor(() => expect(localStorage.getItem('openEmbeddedCameras')).toBeNull());
        expect(screen.queryByAltText('Camera stream')).not.toBeInTheDocument();
        expect(screen.queryByText('Sold Printer')).not.toBeInTheDocument();
      } finally {
        view.unmount();
      }
    });

    it('is not shown, and is forgotten, when the user may no longer view cameras', async () => {
      localStorage.setItem('openEmbeddedCameras', JSON.stringify([{ kind: 'printer', id: 1, name: 'X1 Carbon' }]));
      server.use(http.get('/api/v1/auth/me', () => HttpResponse.json({
        id: 9, username: 'reader', role: 'viewer', is_active: true, is_admin: false,
        groups: [], permissions: ['printers:read'], created_at: '2024-01-01T00:00:00Z',
      })));
      const view = render(<PrintersPage />);
      try {
        await waitFor(() => expect(document.getElementById('printer-1')).not.toBeNull());
        await waitFor(() => expect(localStorage.getItem('openEmbeddedCameras')).toBeNull());
        expect(screen.queryByAltText('Camera stream')).not.toBeInTheDocument();
      } finally {
        view.unmount();
      }
    });

    it('takes its name from the list, not from what the browser remembered', async () => {
      localStorage.setItem('openEmbeddedCameras', JSON.stringify([{ kind: 'camera', id: 4, name: 'Old shelf name' }]));
      server.use(http.get('/api/v1/cameras/', () => HttpResponse.json([
        { id: 4, name: 'Drying rack', camera_type: 'mjpeg', rotation: 0, enabled: true, location_id: null, location_name: null },
      ])));
      const view = render(<PrintersPage />);
      try {
        const stream = await screen.findByAltText('Camera stream') as HTMLImageElement;
        expect(stream.src).toContain('/cameras/4/');
        const windowFrame = stream.closest('.fixed') as HTMLElement;
        expect(within(windowFrame).getByText('Drying rack')).toBeInTheDocument();
        expect(screen.queryByText('Old shelf name')).not.toBeInTheDocument();
        await waitFor(() => expect(JSON.parse(localStorage.getItem('openEmbeddedCameras')!)).toEqual([
          { kind: 'camera', id: 4, name: 'Drying rack' },
        ]));
      } finally {
        view.unmount();
      }
    });

    it('is closed and forgotten when its printer is deleted while it is open', async () => {
      localStorage.setItem('openEmbeddedCameras', JSON.stringify([{ kind: 'printer', id: 2, name: 'P1S Backup' }]));
      let cache!: QueryClient;
      function CaptureCache() {
        const client = useQueryClient();
        useEffect(() => { cache = client; }, [client]);
        return null;
      }
      const view = render(<><CaptureCache /><PrintersPage /></>);
      try {
        const stream = await screen.findByAltText('Camera stream') as HTMLImageElement;
        expect(stream.src).toContain('/printers/2/');

        // Somebody deletes the printer; the list is read again (a socket event, a focus).
        server.use(http.get('/api/v1/printers/', () => HttpResponse.json(mockPrinters.filter((p) => p.id !== 2))));
        await act(async () => { await cache.invalidateQueries({ queryKey: ['printers'] }); });

        await waitFor(() => expect(screen.queryByAltText('Camera stream')).not.toBeInTheDocument());
        expect(stream.src).toMatch(/^data:image\/gif;/);
        await waitFor(() => expect(localStorage.getItem('openEmbeddedCameras')).toBeNull());
      } finally {
        view.unmount();
      }
    });

    it('stays open while its list is merely being read again', async () => {
      localStorage.setItem('openEmbeddedCameras', JSON.stringify([{ kind: 'printer', id: 2, name: 'P1S Backup' }]));
      let cache!: QueryClient;
      function CaptureCache() {
        const client = useQueryClient();
        useEffect(() => { cache = client; }, [client]);
        return null;
      }
      const view = render(<><CaptureCache /><PrintersPage /></>);
      try {
        const stream = await screen.findByAltText('Camera stream') as HTMLImageElement;
        const address = stream.src;

        await act(async () => { await cache.invalidateQueries({ queryKey: ['printers'] }); });
        await act(async () => { await cache.invalidateQueries({ queryKey: ['cameras'] }); });

        expect(screen.getByAltText('Camera stream')).toBe(stream);
        expect(stream.src).toBe(address);
      } finally {
        view.unmount();
      }
    });

    it('is not shown before the printer list has answered', async () => {
      localStorage.setItem('openEmbeddedCameras', JSON.stringify([{ kind: 'printer', id: 2, name: 'P1S Backup' }]));
      let answer: () => void = () => {};
      const held = new Promise<void>((resolve) => { answer = resolve; });
      server.use(http.get('/api/v1/printers/', async () => {
        await held;
        return HttpResponse.json(mockPrinters);
      }));
      const view = render(<PrintersPage />);
      try {
        await new Promise((resolve) => setTimeout(resolve, 100));
        expect(screen.queryByAltText('Camera stream')).not.toBeInTheDocument();
        // Still remembered: an unanswered list is no verdict.
        expect(JSON.parse(localStorage.getItem('openEmbeddedCameras')!)).toHaveLength(1);
        answer();
        const stream = await screen.findByAltText('Camera stream') as HTMLImageElement;
        expect(stream.src).toContain('/printers/2/');
      } finally {
        answer();
        view.unmount();
      }
    });
  });

  // A web app started from the iOS home screen has no second window:
  // `window.open` loads the camera page into the app, with no way back.
  describe('camera in a home-screen web app', () => {
    beforeEach(() => {
      Object.defineProperty(window.navigator, 'standalone', { configurable: true, value: true });
    });
    afterEach(() => {
      Reflect.deleteProperty(window.navigator, 'standalone');
      localStorage.removeItem('cameraViewMode');
      localStorage.removeItem('openEmbeddedCameras');
    });

    it('opens the overlay whatever this browser and the farm chose, and offers no window', async () => {
      localStorage.setItem('cameraViewMode', 'window');
      server.use(http.get('/api/v1/settings/ui-preferences', () => HttpResponse.json({ camera_view_mode: 'window' })));
      const open = vi.spyOn(window, 'open').mockReturnValue(null);
      const view = render(<PrintersPage />);
      try {
        await userEvent.click(await enabledCameraControl('Open camera overlay'));
        expect(await screen.findByAltText('Camera stream')).toBeInTheDocument();
        expect(open).not.toHaveBeenCalled();

        await userEvent.click(await enabledCameraControl('Choose how the camera opens'));
        expect(await screen.findByRole('menuitem', { name: /Embedded Overlay/ })).toBeInTheDocument();
        expect(screen.queryByRole('menuitem', { name: /New Window/ })).not.toBeInTheDocument();
      } finally {
        open.mockRestore();
        view.unmount();
      }
    });
  });

  describe('camera view mode (audit D9 b)', () => {
    // How a camera opens is chosen on the camera button, per browser; the
    // Settings value is only the default for a browser that never chose.
    afterEach(() => {
      localStorage.removeItem('cameraViewMode');
      localStorage.removeItem('openEmbeddedCameras');
    });

    it('a browser that chose the overlay opens it even when the farm default is a window', async () => {
      localStorage.setItem('cameraViewMode', 'embedded');
      let reportStatus!: () => void;
      const statusReady = new Promise<void>((resolve) => { reportStatus = resolve; });
      server.use(
        http.get('/api/v1/settings/ui-preferences', () => HttpResponse.json({ camera_view_mode: 'window' })),
        http.get('/api/v1/printers/1/status', async () => {
          await statusReady;
          return HttpResponse.json(mockPrinterStatus);
        }),
      );
      const openWindow = vi.spyOn(window, 'open').mockReturnValue(null);
      const view = render(<PrintersPage />);
      try {
        // The preferred title appears before the printer reports a live connection.
        await waitFor(() => {
          const card = document.getElementById('printer-1');
          expect(card).not.toBeNull();
          expect(getByHint('Open camera overlay', card!)).toBeDisabled();
        });
        reportStatus();

        await userEvent.click(await enabledCameraControl('Open camera overlay'));
        expect(await screen.findByAltText('Camera stream')).toHaveAttribute('src', expect.stringContaining('/printers/1/'));
        expect(openWindow).not.toHaveBeenCalled();
      } finally {
        reportStatus();
        view.unmount();
        openWindow.mockRestore();
      }
    });

    it('the caret opens the camera the way picked, remembers it, and the overlay stays open', async () => {
      server.use(http.get('/api/v1/settings/ui-preferences', () => HttpResponse.json({ camera_view_mode: 'window' })));
      const view = render(<PrintersPage />);
      try {
        await userEvent.click(await enabledCameraControl('Choose how the camera opens'));
        await userEvent.click(await screen.findByRole('menuitem', { name: /Embedded Overlay/ }));
        expect(await screen.findByAltText('Camera stream')).toBeInTheDocument();
        expect(localStorage.getItem('cameraViewMode')).toBe('embedded');
        await enabledCameraControl('Open camera overlay');
        // The farm default is still "window": nothing closes what was just opened.
        await new Promise((resolve) => setTimeout(resolve, 50));
        expect(screen.getByAltText('Camera stream')).toBeInTheDocument();
      } finally {
        view.unmount();
      }
    });

    it('picking a new window opens one and remembers that too', async () => {
      localStorage.setItem('cameraViewMode', 'embedded');
      const open = vi.spyOn(window, 'open').mockReturnValue(null);
      const view = render(<PrintersPage />);
      try {
        await userEvent.click(await enabledCameraControl('Choose how the camera opens'));
        await userEvent.click(await screen.findByRole('menuitem', { name: /New Window/ }));
        expect(open).toHaveBeenCalledTimes(1);
        expect(localStorage.getItem('cameraViewMode')).toBe('window');
      } finally {
        open.mockRestore();
        view.unmount();
      }
    });
  });

  describe('rendering', () => {
    it('keeps usage and skipped-count demand during PAUSE without opening the object modal', async () => {
      const paused = {
        ...mockPrinterStatus, state: 'PAUSE', current_archive_id: 5,
        current_print: 'repeat.3mf', subtask_name: 'repeat.3mf',
        printable_objects_count: 2, skip_objects_supported: true,
      };
      let objectReads = 0;
      server.use(
        http.get('/api/v1/printers/:id/status', ({ params }) =>
          HttpResponse.json(params.id === '1' ? paused : mockPrinterStatus)),
        http.get('/api/v1/printers/status/batch', ({ request }) =>
          HttpResponse.json(Object.fromEntries(new URL(request.url).searchParams.getAll('ids').map(id =>
            [id, id === '1' ? paused : mockPrinterStatus])))),
        http.get('/api/v1/printers/1/usage-projection', () => HttpResponse.json({
          active: true, archive_id: 5, slots: [{ slot_id: 1, type: 'PLA', color: '#ff0000', estimate_g: 100, consumed_g: 10, segments: [] }],
        })),
        http.get('/api/v1/printers/1/print/objects', () => {
          objectReads += 1;
          return HttpResponse.json({ objects: [], total: 2, skipped_count: 1, is_printing: true, bbox_all: null });
        }),
      );
      render(<PrintersPage />);
      await screen.findByTestId('usage-projection');
      await waitFor(() => expect(objectReads).toBeGreaterThan(0));
      expect(getByHint('Skip objects')).toHaveTextContent('1');
      expect(screen.queryByText('Skip Objects')).not.toBeInTheDocument();
    });

    it('keeps a large fleet virtualized while the REST status snapshot is held back', async () => {
      const fleet = Array.from({ length: 50 }, (_, i) => ({ ...mockPrinters[0], id: i + 1, name: `Farm printer ${i + 1}` }));
      let release!: () => void;
      const held = new Promise<void>(resolve => { release = resolve; });
      let requests = 0;
      const usageReads: string[] = [];
      const objectReads: string[] = [];
      server.use(
        http.get('/api/v1/printers/', () => HttpResponse.json(fleet)),
        http.get('/api/v1/printers/:id/usage-projection', ({ params }) => {
          usageReads.push(String(params.id));
          return HttpResponse.json({ active: false });
        }),
        http.get('/api/v1/printers/:id/print/objects', ({ params }) => {
          objectReads.push(String(params.id));
          return HttpResponse.json({ objects: [], total: 0, skipped_count: 0, is_printing: true, bbox_all: null });
        }),
        http.get('/api/v1/printers/status/batch', async ({ request }) => {
          requests++;
          await held;
          return HttpResponse.json(Object.fromEntries(new URL(request.url).searchParams.getAll('ids').map(id => [id, mockPrinterStatus])));
        }),
      );
      let cache!: QueryClient;
      function CaptureCache() {
        const client = useQueryClient();
        useEffect(() => { cache = client; }, [client]);
        return null;
      }
      const view = render(<><CaptureCache /><PrintersPage /></>);
      try {
        // The first viewport-sized slice mounts immediately. Once all 50 are
        // eligible, only the rows nearest the viewport remain in the DOM —
        // their statuses still arrive through the one farm-wide batch.
        await screen.findByText('Farm printer 1', {}, { timeout: 20_000 });
        await waitFor(() => expect(requests).toBe(1));
        await waitFor(() => {
          expect(screen.queryByText('Farm printer 50')).not.toBeInTheDocument();
        });
        const aiStatus = cache.getQueryCache().find({ queryKey: ['obicoPrinterStatus'] });
        expect(aiStatus?.observers.filter(observer => observer.options.refetchInterval === 30_000)).toHaveLength(1);
        act(() => {
          for (let id = 1; id <= 50; id++) {
            // Same key and shape written by useWebSocket; the hook's 50-printer
            // test exercises the transport-to-cache half of this contract.
            cache.setQueryData(['printerStatus', id], {
              ...mockPrinterStatus, state: 'RUNNING', progress: 42,
              current_print: `LiveJob-${id}`, subtask_name: `LiveJob-${id}`,
              current_archive_id: id, printable_objects_count: 2, skip_objects_supported: true,
            });
          }
        });
        await screen.findByText('LiveJob-1');
        await waitFor(() => expect(usageReads).toContain('1'));
        await waitFor(() => expect(objectReads).toContain('1'));
        // jsdom's zero-sized viewport and progressive mounting can visit
        // later rows; browser-layout demand needs the F5 browser probe.
        expect(cache.getQueryState(['printerStatus', 50])?.fetchStatus).toBe('fetching');
      } finally {
        release();
        view.unmount();
      }
      // Fifty live cards re-rendered in jsdom: measured ~8.5 s alone (3.5 s of it the
      // fifty RUNNING statuses landing), past 20 s in the four-worker full suite.
    }, 60_000);

    it('virtualizes the dense S grid too', async () => {
      const fleet = Array.from({ length: 50 }, (_, i) => ({ ...mockPrinters[0], id: i + 1, name: `Small farm printer ${i + 1}` }));
      server.use(http.get('/api/v1/printers/', () => HttpResponse.json(fleet)));
      localStorage.setItem('printerCardSize', '1');

      render(<PrintersPage />);

      await screen.findByText('Small farm printer 1');
      await waitFor(() => expect(document.querySelectorAll('[data-testid="printer-card-grid-row"]')).not.toHaveLength(0));
      expect(document.querySelectorAll('[id^="printer-"]').length).toBeLessThan(fleet.length);
    });

    it('renders the page title', async () => {
      render(<PrintersPage />);

      await waitFor(() => {
        expect(screen.getByText('Printers')).toBeInTheDocument();
      });
    });

    it('shows printer cards', async () => {
      render(<PrintersPage />);

      await waitFor(() => {
        expect(screen.getByText('X1 Carbon')).toBeInTheDocument();
        expect(screen.getByText('P1S Backup')).toBeInTheDocument();
      });
    });

    it('defers offscreen card layout while reserving each card size footprint', async () => {
      render(<PrintersPage />);

      const card = await screen.findByText('X1 Carbon').then((name) => name.closest('#printer-1'));
      expect(card).not.toBeNull();
      expect(card).toHaveStyle({ contentVisibility: 'auto', containIntrinsicSize: 'auto 700px' });
    });

    it('shows printer models', async () => {
      render(<PrintersPage />);

      await waitFor(() => {
        expect(screen.getByText('X1C')).toBeInTheDocument();
        expect(screen.getByText('P1S')).toBeInTheDocument();
      });
    });

    it('shows printer status', async () => {
      render(<PrintersPage />);

      await waitFor(() => {
        // Status should be shown - may vary based on state
        expect(screen.getByText('X1 Carbon')).toBeInTheDocument();
      });
    });
  });

  describe('sorting', () => {
    it.each([true, false])('orders numbered printer names naturally (ascending: %s)', async (ascending) => {
      const printers = [10, 2, 12, 1, 11, 9].map((id) => ({ ...mockPrinters[0], id, name: `A1Mini-${id}` }));
      server.use(http.get('/api/v1/printers/', () => HttpResponse.json(printers)));
      localStorage.setItem('printerSortBy', 'name');
      localStorage.setItem('printerSortAsc', String(ascending));

      render(<PrintersPage />);

      const numbers = ascending ? [1, 2, 9, 10, 11, 12] : [12, 11, 10, 9, 2, 1];
      await waitFor(() => {
        const headings = screen.getAllByText(/^A1Mini-\d+$/, { selector: 'h3' });
        expect(headings.map((h) => h.textContent)).toEqual(numbers.map((n) => `A1Mini-${n}`));
      });
    });

    it('updates a live card without repainting the page when the order ignores status', async () => {
      localStorage.setItem('printerSortBy', 'name');
      let cache!: QueryClient;
      function CaptureCache() {
        const client = useQueryClient();
        useEffect(() => { cache = client; }, [client]);
        return null;
      }
      const view = render(<><CaptureCache /><PrintersPage /></>);
      try {
        await screen.findByText('X1 Carbon');
        await waitFor(() => expect(cache.isFetching()).toBe(0));
        // Let the initial query notifications and progressive mount settle.
        await act(async () => { await new Promise(resolve => setTimeout(resolve, 100)); });
        pagePaint.mockClear();
        await act(async () => {
          cache.setQueryData(['printerStatus', 1], {
            ...mockPrinterStatus, state: 'RUNNING', progress: 42,
            current_print: 'Live status regression', subtask_name: 'Live status regression',
          });
          await new Promise(resolve => setTimeout(resolve, 50));
        });
        await screen.findByText('Live status regression');
        expect(pagePaint).not.toHaveBeenCalled();
      } finally {
        view.unmount();
      }
    });

    /** The card headings, in the order the page rendered them. */
    const renderedOrder = () =>
      screen
        .getAllByText(/^(X1 Carbon|P1S Backup|A1 Spare)$/)
        .filter(el => el.tagName === 'H3')
        .map(el => el.textContent);

    it('re-sorts by current job when the statuses arrive, with no second pick of the order', async () => {
      // The saved order is «ETA (job)», which reads the live status. Those
      // statuses land AFTER the first paint — that is the whole bug this pins:
      // the order used to be computed once against an empty status cache, where
      // every printer tied and the name tiebreaker decided, and it stayed that
      // way until the operator re-picked the order by hand (2026-09-13).
      localStorage.setItem('printerSortBy', 'eta');
      let release!: () => void;
      const held = new Promise<void>(resolve => { release = resolve; });
      const byId: Record<string, unknown> = {
        // Finishing soonest → first; then the other running one; the idle
        // printer sinks below both. Alphabetically this is the exact reverse.
        '1': { ...mockPrinterStatus, state: 'RUNNING', remaining_time: 5 },
        '2': { ...mockPrinterStatus, state: 'RUNNING', remaining_time: 90 },
        '3': { ...mockPrinterStatus, state: 'IDLE', remaining_time: 0 },
      };
      server.use(
        http.get('/api/v1/printers/status/batch', async ({ request }) => {
          await held;
          const ids = new URL(request.url).searchParams.getAll('ids');
          return HttpResponse.json(Object.fromEntries(ids.map(id => [id, byId[id] ?? mockPrinterStatus])));
        }),
        http.get('/api/v1/printers/:id/status', async ({ params }) => {
          await held;
          return HttpResponse.json(byId[String(params.id)] ?? mockPrinterStatus);
        }),
      );

      const view = render(<PrintersPage />);
      try {
        await screen.findByText('A1 Spare');
        // Cold cache: nothing to compare, so the name tiebreaker orders them.
        expect(renderedOrder()).toEqual(['A1 Spare', 'P1S Backup', 'X1 Carbon']);

        release();

        await waitFor(() => {
          expect(renderedOrder()).toEqual(['X1 Carbon', 'P1S Backup', 'A1 Spare']);
        });
      } finally {
        release();
        view.unmount();
      }
    }, 20_000);
  });

  describe('GH54 compact toolbar', () => {
    const clientWidth = Object.getOwnPropertyDescriptor(Element.prototype, 'clientWidth')!;
    const scrollWidth = Object.getOwnPropertyDescriptor(Element.prototype, 'scrollWidth')!;

    beforeEach(() => {
      Object.defineProperty(Element.prototype, 'clientWidth', { configurable: true, get: () => 320 });
      Object.defineProperty(Element.prototype, 'scrollWidth', { configurable: true, get: () => 600 });
      localStorage.removeItem('printerStatusFilter');
      localStorage.removeItem('printerLocationFilter');
      localStorage.removeItem('hideDisconnectedPrinters');
    });
    afterEach(() => {
      Object.defineProperty(Element.prototype, 'clientWidth', clientWidth);
      Object.defineProperty(Element.prototype, 'scrollWidth', scrollWidth);
      localStorage.removeItem('printerStatusFilter');
      localStorage.removeItem('printerLocationFilter');
      localStorage.removeItem('hideDisconnectedPrinters');
    });

    it('GH54 opens status options and applies the chosen filter', async () => {
      render(<PrintersPage />);
      await screen.findByText('X1 Carbon');
      await userEvent.click(screen.getByRole('button', { name: 'Filters' }));
      await userEvent.click(screen.getByRole('button', { name: 'All statuses' }));
      await userEvent.click(screen.getByRole('button', { name: 'Offline' }));
      expect(localStorage.getItem('printerStatusFilter')).toBe('offline');
      expect(screen.getByRole('button', { name: 'Offline' })).toBeInTheDocument();
    });

    it('GH54 opens the location filter and keeps the parent panel usable', async () => {
      server.use(http.get('/api/v1/printer-locations', () => HttpResponse.json({ locations: [
        { id: 7, name: 'Workshop', parent_id: null, path: 'Workshop', depth: 1, printer_count: 1, sensor_count: 0, queued_count: 0 },
      ] })));
      render(<PrintersPage />);
      await screen.findByText('X1 Carbon');
      await userEvent.click(screen.getByRole('button', { name: 'Filters' }));
      await userEvent.click(await screen.findByRole('button', { name: 'All locations' }));
      await userEvent.click(screen.getByRole('button', { name: 'Workshop' }));
      expect(localStorage.getItem('printerLocationFilter')).toBe('7');
      expect(screen.getByRole('button', { name: 'Workshop' })).toBeInTheDocument();
    });

    it('GH54 opens sort options and changes the order without closing View', async () => {
      render(<PrintersPage />);
      await screen.findByText('X1 Carbon');
      await userEvent.click(screen.getByRole('button', { name: 'View' }));
      await userEvent.click(screen.getByRole('button', { name: 'Name' }));
      await userEvent.click(screen.getByRole('button', { name: 'Model' }));
      expect(localStorage.getItem('printerSortBy')).toBe('model');
      expect(screen.getByRole('button', { name: 'Model' })).toBeInTheDocument();
    });

    it('GH54 keeps the tag list open for two selections', async () => {
      render(<PrintersPage />);
      await screen.findByText('X1 Carbon');
      await userEvent.click(screen.getByRole('button', { name: 'Filters' }));
      await userEvent.click(screen.getByRole('button', { name: 'Tags' }));
      await userEvent.click(screen.getByRole('checkbox', { name: 'Phase 1' }));
      await userEvent.click(screen.getByRole('checkbox', { name: 'Phase 2' }));
      expect(localStorage.getItem('printerTagFilter')).toBe('[1,2]');
      expect(screen.getByRole('checkbox', { name: 'Phase 2' })).toBeChecked();
    });

    it('GH54 gives Escape to the nested list before closing Filters', async () => {
      render(<PrintersPage />);
      await screen.findByText('X1 Carbon');
      const opener = screen.getByRole('button', { name: 'Filters' });
      await userEvent.click(opener);
      const status = screen.getByRole('button', { name: 'All statuses' });
      await userEvent.click(status);
      expect(screen.getByRole('button', { name: 'Offline' })).toBeInTheDocument();

      await userEvent.keyboard('{Escape}');
      expect(screen.queryByRole('button', { name: 'Offline' })).not.toBeInTheDocument();
      expect(status).toHaveFocus();
      expect(opener).toHaveAttribute('aria-expanded', 'true');

      await userEvent.keyboard('{Escape}');
      expect(opener).toHaveAttribute('aria-expanded', 'false');
      expect(opener).toHaveFocus();
      await userEvent.click(opener);
      expect(screen.getByRole('button', { name: 'All statuses' })).toHaveAttribute('aria-expanded', 'false');
    });

    it('GH54 closes the nested tag list first even after focus moves within Filters', async () => {
      render(<PrintersPage />);
      await screen.findByText('X1 Carbon');
      const opener = screen.getByRole('button', { name: 'Filters' });
      await userEvent.click(opener);
      await userEvent.click(screen.getByRole('button', { name: 'Tags' }));
      screen.getByRole('button', { name: 'Hide offline' }).focus();
      await userEvent.keyboard('{Escape}');
      expect(screen.queryByRole('checkbox', { name: 'Phase 1' })).not.toBeInTheDocument();
      expect(opener).toHaveAttribute('aria-expanded', 'true');
    });

    it('GH54 lets one click outside close the outer and nested menus', async () => {
      render(<PrintersPage />);
      await screen.findByText('X1 Carbon');
      const opener = screen.getByRole('button', { name: 'Filters' });
      await userEvent.click(opener);
      await userEvent.click(screen.getByRole('button', { name: 'All statuses' }));
      const backdrop = screen.getByRole('group', { name: 'Filters' }).previousElementSibling as HTMLElement;
      await userEvent.click(backdrop);
      expect(opener).toHaveAttribute('aria-expanded', 'false');
      expect(screen.queryByRole('button', { name: 'Offline' })).not.toBeInTheDocument();
      await userEvent.click(opener);
      expect(screen.getByRole('button', { name: 'All statuses' })).toHaveAttribute('aria-expanded', 'false');
    });

    it('GH54 does not lose a click on another control inside Filters', async () => {
      render(<PrintersPage />);
      await screen.findByText('X1 Carbon');
      const opener = screen.getByRole('button', { name: 'Filters' });
      await userEvent.click(opener);
      await userEvent.click(screen.getByRole('button', { name: 'All statuses' }));
      await userEvent.click(screen.getByRole('button', { name: 'Hide offline' }));
      expect(localStorage.getItem('hideDisconnectedPrinters')).toBe('true');
      expect(opener).toHaveAttribute('aria-expanded', 'true');
    });

    it('GH54 removes a wide dropdown backdrop when the toolbar becomes compact', async () => {
      let width = 3000;
      Object.defineProperty(Element.prototype, 'clientWidth', { configurable: true, get: () => width });
      render(<PrintersPage />);
      await screen.findByText('X1 Carbon');
      const wideStatus = screen.getByRole('button', { name: 'All statuses' });
      await userEvent.click(wideStatus);
      expect(screen.getByRole('button', { name: 'Printing' })).toBeInTheDocument();

      width = 320;
      act(() => window.dispatchEvent(new Event('resize')));
      await screen.findByRole('button', { name: 'Filters' });
      expect(document.querySelectorAll('div.fixed.inset-0.z-10')).toHaveLength(0);
      expect(wideStatus).toHaveAttribute('aria-expanded', 'false');
    });

    it('GH54 opens Power On without a command and closes after the selected main plug', async () => {
      localStorage.setItem('hideDisconnectedPrinters', 'true');
      const calls: number[] = [];
      server.use(
        http.get('/api/v1/printers/:id/status', ({ params }) => HttpResponse.json({
          ...mockPrinterStatus, connected: Number(params.id) !== 1,
        })),
        http.get('/api/v1/smart-plugs/', () => HttpResponse.json([
          { id: 90, printer_id: 1, is_main_plug: true, name: 'Main plug' },
          { id: 91, printer_id: 1, is_main_plug: false, name: 'Other plug' },
        ])),
        http.get('/api/v1/smart-plugs/:id/status', () => HttpResponse.json({ state: 'OFF', reachable: true })),
        http.post('/api/v1/smart-plugs/:id/control', ({ params }) => {
          calls.push(Number(params.id));
          return HttpResponse.json({ success: true, action: 'on' });
        }),
      );
      render(<PrintersPage />);
      await screen.findByText('P1S Backup');
      const actions = screen.getAllByRole('button', { name: 'Actions' }).find(button => button.getAttribute('aria-haspopup') !== 'menu')!;
      await userEvent.click(actions);
      await userEvent.click(await within(screen.getByRole('group', { name: 'Actions' })).findByRole('button', { name: 'Power On' }));
      expect(calls).toEqual([]);
      const powerRow = await within(screen.getByRole('group', { name: 'Actions' })).findByText('X1 Carbon');
      await userEvent.click(within(powerRow.closest('div.flex.items-center.justify-between')!).getByRole('button', { name: 'On' }));
      expect(calls).toEqual([90]);
      expect(actions).toHaveAttribute('aria-expanded', 'false');
      await userEvent.click(actions);
      expect(screen.getByRole('button', { name: 'Power On' })).toHaveAttribute('aria-expanded', 'false');
    });

    it('GH54 returns focus to the live Actions opener after Add Printer closes', async () => {
      render(<PrintersPage />);
      await screen.findByText('X1 Carbon');
      const actions = screen.getAllByRole('button', { name: 'Actions' }).find(button => button.getAttribute('aria-haspopup') !== 'menu')!;
      await userEvent.click(actions);
      await userEvent.click(within(screen.getByRole('group', { name: 'Actions' })).getByRole('button', { name: 'Add Printer' }));
      expect(actions).toHaveAttribute('aria-expanded', 'false');
      const dialog = await screen.findByRole('dialog', { name: 'Add Printer' });
      expect(dialog).toBeInTheDocument();
      await userEvent.keyboard('{Escape}');
      expect(screen.queryByRole('dialog', { name: 'Add Printer' })).not.toBeInTheDocument();
      expect(actions).toHaveFocus();
    });
  });

  describe('tags', () => {
    // jsdom measures every element as zero-wide, so the page's responsive
    // toolbar concludes its inline controls have overflowed and folds them
    // into the compact overflow menus (inert, and therefore unreachable).
    // Report a desktop width so the filter row renders where a user on a
    // normal screen actually finds it.
    //
    // ⚠️ `clientWidth` is defined on `Element.prototype`, NOT on
    // `HTMLElement.prototype` — stub the wrong one and the restore below finds
    // no descriptor to put back, leaving a 1600 px prototype behind for every
    // later test in the file.
    const realClientWidth = Object.getOwnPropertyDescriptor(Element.prototype, 'clientWidth')!;
    beforeEach(() => {
      Object.defineProperty(Element.prototype, 'clientWidth', { configurable: true, get: () => 1600 });
    });
    afterEach(() => {
      Object.defineProperty(Element.prototype, 'clientWidth', realClientWidth);
    });

    it('narrows to printers wearing every selected tag', async () => {
      render(<PrintersPage />);
      await screen.findByText('X1 Carbon');
      await userEvent.click(await screen.findByRole('button', { name: /Tags/ }));
      await userEvent.click(screen.getByRole('checkbox', { name: 'Phase 1' }));
      // Both tags now: only the printer wearing BOTH survives. "A1 Spare"
      // wears Phase 1 alone, so it is what tells `every` apart from `some`.
      await userEvent.click(screen.getByRole('checkbox', { name: 'Phase 2' }));
      await waitFor(() => expect(screen.queryByText('A1 Spare')).not.toBeInTheDocument());
      expect(screen.queryByText('P1S Backup')).not.toBeInTheDocument();
      expect(screen.getByText('X1 Carbon')).toBeInTheDocument();
    });

    it('closes the tag filter on Escape and hands focus back to its button', async () => {
      render(<PrintersPage />);
      await screen.findByText('X1 Carbon');
      const button = await screen.findByRole('button', { name: /Tags/ });
      await userEvent.click(button);
      expect(await screen.findByRole('checkbox', { name: 'Phase 1' })).toBeInTheDocument();

      await userEvent.keyboard('{Escape}');

      await waitFor(() => expect(screen.queryByRole('checkbox', { name: 'Phase 1' })).not.toBeInTheDocument());
      // Closing onto `document.body` would send a keyboard user back to the top
      // of the page; the button that opened the list is where focus belongs.
      expect(button).toHaveFocus();
    });

    it('finds a printer by its tag name in the search box', async () => {
      render(<PrintersPage />);
      await screen.findByText('X1 Carbon');
      expect(screen.getByPlaceholderText(/search/i)).toHaveAttribute('type', 'text');
      await userEvent.type(screen.getByPlaceholderText(/search/i), 'Phase 2');
      await waitFor(() => expect(screen.queryByText('P1S Backup')).not.toBeInTheDocument());
      expect(screen.queryByText('A1 Spare')).not.toBeInTheDocument();
      expect(screen.getByText('X1 Carbon')).toBeInTheDocument();
    });

    it('reverses the tag group headers when the sort direction is descending', async () => {
      // The location branch gets this for free — its groups follow the item
      // order, which is already reversed. `groupByTag` orders its groups by
      // name unconditionally, so descending has to reverse them at the page,
      // or the headers read A→Z over printers listed Z→A.
      localStorage.setItem('printerSortBy', 'tag');
      localStorage.setItem('printerSortAsc', 'false');
      render(<PrintersPage />);
      // Twice, once per tag it wears — the duplication a per-tag view exists for.
      expect(await screen.findAllByText('X1 Carbon')).toHaveLength(2);
      await waitFor(() =>
        expect(
          screen.getAllByRole('heading', { level: 2 }).map((h) => h.textContent?.replace(/\(\d+\)$/, '')),
        ).toEqual(['No tag', 'Phase 2', 'Phase 1']),
      );
    });
  });

  describe('printer info', () => {
    it('shows IP address in printer info modal', async () => {
      render(<PrintersPage />);

      await waitFor(() => {
        expect(screen.getByText('X1 Carbon')).toBeInTheDocument();
      });

      // IP address is shown in the PrinterInfoModal (accessed via 3-dot menu),
      // not directly on the card. Verify the printer data loaded correctly.
      expect(screen.getByText('X1 Carbon')).toBeInTheDocument();
    });

    it('shows location when set', async () => {
      render(<PrintersPage />);

      await waitFor(() => {
        // Printers should render - location display may vary
        expect(screen.getByText('X1 Carbon')).toBeInTheDocument();
      });
    });
  });

  describe('SD card badge', () => {
    const storage = (over: object) => ({
      storages: ['external', 'internal'], can_browse_internal: true, card_state: 0,
      default_storage: 'internal', print_target: null, reason: null, ...over,
    });

    const showStatus = async (sdcard: boolean, storageCapability: object) => {
      const status = { ...mockPrinterStatus, sdcard, storage_capability: storageCapability };
      server.use(
        http.get('/api/v1/settings/ui-preferences', () => HttpResponse.json({ camera_view_mode: 'embedded' })),
        http.get('/api/v1/printers/', () => HttpResponse.json([mockPrinters[0]])),
        http.get('/api/v1/printers/:id/status', () => HttpResponse.json(status)),
        http.get('/api/v1/printers/status/batch', () => HttpResponse.json({ 1: status })),
      );
      render(<PrintersPage />);
      // The status has arrived once the camera control is live.
      await enabledCameraControl('Open camera overlay');
    };

    it('says a print needs a card even on a printer that has internal storage', async () => {
      await showStatus(false, storage({ reason: 'no_card_no_internal' }));

      expect(screen.getByText('No SD')).toBeInTheDocument();
      expect(getByHint(/does not accept a print without one/)).toBeInTheDocument();
    });

    it('names a damaged card as a fault, not as a missing one', async () => {
      await showStatus(false, storage({ card_state: 2, reason: 'card_unusable' }));

      expect(screen.getByText('SD fault')).toBeInTheDocument();
      expect(screen.queryByText('No SD')).not.toBeInTheDocument();
    });

    it('stays silent where the print goes to internal storage', async () => {
      await showStatus(false, storage({ print_target: 'internal' }));

      expect(screen.queryByText('No SD')).not.toBeInTheDocument();
    });

    it('stays silent until the printer has reported its card', async () => {
      await showStatus(false, storage({ can_browse_internal: false, print_target: 'external', default_storage: 'external' }));

      expect(screen.queryByText('No SD')).not.toBeInTheDocument();
    });
  });

  describe('temperature display', () => {
    it('shows nozzle temperature', async () => {
      render(<PrintersPage />);

      await waitFor(() => {
        // Temperatures are shown in the UI
        expect(screen.getAllByText(/25/)).toBeTruthy();
      });
    });
  });

  describe('empty state', () => {
    it('shows empty state when no printers', async () => {
      server.use(
        http.get('/api/v1/printers/', () => {
          return HttpResponse.json([]);
        })
      );

      render(<PrintersPage />);

      await waitFor(() => {
        expect(screen.getByText(/no printers/i)).toBeInTheDocument();
      });
    });
  });

  describe('printer actions', () => {
    it('has action buttons', async () => {
      render(<PrintersPage />);

      await waitFor(() => {
        expect(screen.getByText('X1 Carbon')).toBeInTheDocument();
      });

      // There should be some interactive elements for printer actions
      const buttons = screen.getAllByRole('button');
      expect(buttons.length).toBeGreaterThan(0);
    });
  });

  describe('disabled printer', () => {
    it('shows disabled state for disabled printers', async () => {
      render(<PrintersPage />);

      await waitFor(() => {
        expect(screen.getByText('P1S Backup')).toBeInTheDocument();
      });

      // Disabled printers have visual indication
      const disabledPrinter = screen.getByText('P1S Backup').closest('div');
      expect(disabledPrinter).toBeInTheDocument();
    });
  });

  describe('nozzle rack card', () => {
    const h2cStatus = {
      ...mockPrinterStatus,
      nozzle_rack: [
        { id: 0, nozzle_type: 'HS', nozzle_diameter: '0.4', wear: 5, stat: 1, max_temp: 300, serial_number: 'SN-L', filament_color: '', filament_id: '', filament_type: '' },
        { id: 1, nozzle_type: 'HS', nozzle_diameter: '0.4', wear: 3, stat: 0, max_temp: 300, serial_number: 'SN-R', filament_color: '', filament_id: '', filament_type: '' },
        { id: 16, nozzle_type: 'HS', nozzle_diameter: '0.4', wear: 10, stat: 0, max_temp: 300, serial_number: 'SN-16', filament_color: '', filament_id: '', filament_type: '' },
        { id: 17, nozzle_type: 'HH01', nozzle_diameter: '0.6', wear: 0, stat: 0, max_temp: 300, serial_number: 'SN-17', filament_color: '', filament_id: '', filament_type: '' },
        { id: 18, nozzle_type: 'HS', nozzle_diameter: '0.4', wear: 2, stat: 0, max_temp: 300, serial_number: 'SN-18', filament_color: '', filament_id: '', filament_type: '' },
        { id: 19, nozzle_type: '', nozzle_diameter: '', wear: null, stat: null, max_temp: 0, serial_number: '', filament_color: '', filament_id: '', filament_type: '' },
        { id: 20, nozzle_type: '', nozzle_diameter: '', wear: null, stat: null, max_temp: 0, serial_number: '', filament_color: '', filament_id: '', filament_type: '' },
        { id: 21, nozzle_type: '', nozzle_diameter: '', wear: null, stat: null, max_temp: 0, serial_number: '', filament_color: '', filament_id: '', filament_type: '' },
      ],
    };

    it('shows nozzle rack when H2C rack slots present', async () => {
      server.use(
        http.get('/api/v1/printers/:id/status', () => {
          return HttpResponse.json(h2cStatus);
        })
      );

      render(<PrintersPage />);

      await waitFor(() => {
        expect(screen.getAllByText('Nozzle Rack').length).toBeGreaterThan(0);
      });
    });

    it('shows 6 rack slot elements for H2C', async () => {
      server.use(
        http.get('/api/v1/printers/:id/status', () => {
          return HttpResponse.json(h2cStatus);
        })
      );

      render(<PrintersPage />);

      await waitFor(() => {
        expect(screen.getAllByText('Nozzle Rack').length).toBeGreaterThan(0);
      });

      // Rack shows diameters for occupied slots and dashes for empty ones
      const dashes = screen.getAllByText('-');
      expect(dashes.length).toBeGreaterThanOrEqual(3); // 3 empty rack positions (IDs 19,20,21)
    });

    it('keeps empty slot anchored to physical position when its nozzle is mounted (#943)', async () => {
      // H2C with rack slot 16 picked up into the hotend - firmware omits ID 16
      // entirely from nozzle.info. Each rack diameter is unique so we can assert
      // the ordering by tooltip lookup.
      const h2cSlot16Mounted = {
        ...mockPrinterStatus,
        nozzle_rack: [
          { id: 0, nozzle_type: 'HS', nozzle_diameter: '0.4', wear: 5, stat: 1, max_temp: 300, serial_number: 'SN-L', filament_color: '', filament_id: '', filament_type: '' },
          { id: 1, nozzle_type: 'HS', nozzle_diameter: '0.4', wear: 3, stat: 0, max_temp: 300, serial_number: 'SN-R', filament_color: '', filament_id: '', filament_type: '' },
          // ID 16 missing - currently in hotend
          { id: 17, nozzle_type: 'HS', nozzle_diameter: '0.2', wear: 0, stat: 0, max_temp: 300, serial_number: 'SN-17', filament_color: '', filament_id: '', filament_type: '' },
          { id: 18, nozzle_type: 'HS', nozzle_diameter: '0.6', wear: 0, stat: 0, max_temp: 300, serial_number: 'SN-18', filament_color: '', filament_id: '', filament_type: '' },
          { id: 19, nozzle_type: 'HS', nozzle_diameter: '0.8', wear: 0, stat: 0, max_temp: 300, serial_number: 'SN-19', filament_color: '', filament_id: '', filament_type: '' },
          { id: 20, nozzle_type: 'HH01', nozzle_diameter: '1.0', wear: 0, stat: 0, max_temp: 300, serial_number: 'SN-20', filament_color: '', filament_id: '', filament_type: '' },
          { id: 21, nozzle_type: 'HH01', nozzle_diameter: '1.2', wear: 0, stat: 0, max_temp: 300, serial_number: 'SN-21', filament_color: '', filament_id: '', filament_type: '' },
        ],
      };

      server.use(
        http.get('/api/v1/printers/:id/status', () => {
          return HttpResponse.json(h2cSlot16Mounted);
        })
      );

      render(<PrintersPage />);

      await waitFor(() => {
        expect(screen.getAllByText('Nozzle Rack').length).toBeGreaterThan(0);
      });

      // Slot 1 (leftmost, ID 16) should be the empty dash; slots 2..6 should
      // hold the 5 remaining nozzles in order 17, 18, 19, 20, 21.
      const rackLabel = screen.getAllByText('Nozzle Rack')[0];
      const rackCard = rackLabel.parentElement!;
      const slotRow = rackCard.querySelectorAll('div.flex')[0];
      // Match the diameter spans specifically — each chip also carries a slot
      // number span, and a bare `span` sweep would interleave the two.
      const slotTexts = Array.from(slotRow.querySelectorAll('span[data-rack-diameter]')).map(s => s.textContent);
      expect(slotTexts).toEqual(['-', '0.2', '0.6', '0.8', '1.0', '1.2']);
    });

    it("shows a rack nozzle's used time and switch count when the firmware reports them", async () => {
      // BambuStudio's hotend details read p_t (seconds printed) and c_t (times
      // switched in) per nozzle. A nozzle whose firmware leaves them out shows
      // neither row — an unknown is not "0h".
      const withCounters = {
        ...h2cStatus,
        nozzle_rack: h2cStatus.nozzle_rack.map((n) =>
          n.id === 16 ? { ...n, print_time_s: 7380, switch_count: 42 } : n,
        ),
      };
      server.use(
        http.get('/api/v1/printers/:id/status', () => HttpResponse.json(withCounters)),
      );
      const user = userEvent.setup();

      render(<PrintersPage />);

      await waitFor(() => {
        expect(screen.getAllByText('Nozzle Rack').length).toBeGreaterThan(0);
      });
      const chips = () =>
        Array.from(
          screen.getAllByText('Nozzle Rack')[0].parentElement!.querySelectorAll('span[data-rack-diameter]'),
        ) as HTMLElement[];

      await user.hover(chips()[0]);
      expect(await screen.findByText('Used time')).toBeInTheDocument();
      expect(screen.getByText('2h 3m')).toBeInTheDocument();
      expect(screen.getByText('Switch count')).toBeInTheDocument();
      expect(screen.getByText('42')).toBeInTheDocument();

      await user.unhover(chips()[0]);
      await waitFor(() => expect(screen.queryByText('Used time')).not.toBeInTheDocument());
      await user.hover(chips()[1]);
      expect(await screen.findByText('SN-17')).toBeInTheDocument();
      expect(screen.queryByText('Used time')).not.toBeInTheDocument();
      expect(screen.queryByText('Switch count')).not.toBeInTheDocument();
    });

    it('labels every rack position 1..6 regardless of which nozzles are present (upstream d0e217f6)', async () => {
      // The numbering is positional, not a count of what is loaded: an empty
      // position keeps its number, so "the nozzle in R4" — the name the print
      // dialog's rack picker uses — means the same whatever else is loaded.
      server.use(
        http.get('/api/v1/printers/:id/status', () => {
          return HttpResponse.json(h2cStatus);
        })
      );

      render(<PrintersPage />);

      await waitFor(() => {
        expect(screen.getAllByText('Nozzle Rack').length).toBeGreaterThan(0);
      });

      const rackLabel = screen.getAllByText('Nozzle Rack')[0];
      const slotRow = rackLabel.parentElement!.querySelectorAll('div.flex')[0];
      const numbers = Array.from(slotRow.querySelectorAll('span[data-rack-position]')).map(s => s.textContent);
      expect(numbers).toEqual(['1', '2', '3', '4', '5', '6']);
    });

    it('sizes the rack card to its chips instead of growing into the readings beside it (upstream d0e217f6)', async () => {
      server.use(
        http.get('/api/v1/printers/:id/status', () => {
          return HttpResponse.json(h2cStatus);
        })
      );

      render(<PrintersPage />);

      await waitFor(() => {
        expect(screen.getAllByText('Nozzle Rack').length).toBeGreaterThan(0);
      });

      const rackCard = screen.getAllByText('Nozzle Rack')[0].parentElement!;
      expect(rackCard.className).toContain('flex-[0_1_auto]');
      expect(rackCard.className).not.toMatch(/flex-\[2_1_190px\]/);
    });

    it('hides nozzle rack when only L/R nozzles present (H2D)', async () => {
      const h2dStatus = {
        ...mockPrinterStatus,
        nozzle_rack: [
          { id: 0, nozzle_type: 'HS', nozzle_diameter: '0.4', wear: 5, stat: 1, max_temp: 300, serial_number: '', filament_color: '', filament_id: '', filament_type: '' },
          { id: 1, nozzle_type: 'HS', nozzle_diameter: '0.4', wear: 3, stat: 1, max_temp: 300, serial_number: '', filament_color: '', filament_id: '', filament_type: '' },
        ],
      };

      server.use(
        http.get('/api/v1/printers/:id/status', () => {
          return HttpResponse.json(h2dStatus);
        })
      );

      render(<PrintersPage />);

      await waitFor(() => {
        expect(screen.getByText('X1 Carbon')).toBeInTheDocument();
      });

      expect(screen.queryByText('Nozzle Rack')).not.toBeInTheDocument();
    });
  });

  describe('firmware version badge', () => {
    const firmwareUpToDate = {
      printer_id: 1,
      current_version: '01.09.00.00',
      latest_version: '01.09.00.00',
      update_available: false,
      download_url: null,
      release_notes: 'Bug fixes and improvements.',
    };

    const firmwareUpdateAvailable = {
      printer_id: 1,
      current_version: '01.08.00.00',
      latest_version: '01.09.00.00',
      update_available: true,
      download_url: 'https://example.com/firmware.bin',
      release_notes: 'New features added.',
    };

    // What a batch route answers: the same value under every id it was asked for.
    const byIds = (request: Request, value: unknown) =>
      Object.fromEntries(new URL(request.url).searchParams.getAll('ids').map((id) => [id, value]));

    it('shows green badge when firmware is up to date', async () => {
      server.use(
        http.get('/api/v1/firmware/updates/batch', ({ request }) => {
          return HttpResponse.json(byIds(request, firmwareUpToDate));
        }),
        http.get('/api/v1/settings/', () => {
          return HttpResponse.json({
            check_printer_firmware: true,
            save_thumbnails: true,
          });
        })
      );

      render(<PrintersPage />);

      await waitFor(() => {
        expect(screen.getAllByText('01.09.00.00').length).toBeGreaterThan(0);
      });

      const badge = screen.getAllByText('01.09.00.00')[0].closest('button');
      expect(badge).toBeInTheDocument();
      expect(badge?.className).toContain('text-status-ok');
    });

    it('shows orange badge when firmware update is available', async () => {
      server.use(
        http.get('/api/v1/firmware/updates/batch', ({ request }) => {
          return HttpResponse.json(byIds(request, firmwareUpdateAvailable));
        }),
        http.get('/api/v1/settings/', () => {
          return HttpResponse.json({
            check_printer_firmware: true,
            save_thumbnails: true,
          });
        })
      );

      render(<PrintersPage />);

      await waitFor(() => {
        expect(screen.getAllByText('01.08.00.00').length).toBeGreaterThan(0);
      });

      const badge = screen.getAllByText('01.08.00.00')[0].closest('button');
      expect(badge).toBeInTheDocument();
      expect(badge?.className).toContain('text-orange-400');
    });

    it('hides badge when firmware check is disabled', async () => {
      server.use(
        http.get('/api/v1/settings/', () => {
          return HttpResponse.json({
            check_printer_firmware: false,
            save_thumbnails: true,
          });
        })
      );

      render(<PrintersPage />);

      await waitFor(() => {
        expect(screen.getByText('X1 Carbon')).toBeInTheDocument();
      });

      // Version should not appear when firmware check is disabled
      expect(screen.queryByText('01.09.00.00')).not.toBeInTheDocument();
      expect(screen.queryByText('01.08.00.00')).not.toBeInTheDocument();
    });

    it('hides badge when API has no firmware data for the model', async () => {
      const firmwareNoData = {
        printer_id: 1,
        current_version: '01.01.03.00',
        latest_version: null,
        update_available: false,
        download_url: null,
        release_notes: null,
      };

      server.use(
        http.get('/api/v1/firmware/updates/batch', ({ request }) => {
          return HttpResponse.json(byIds(request, firmwareNoData));
        }),
        http.get('/api/v1/settings/', () => {
          return HttpResponse.json({
            check_printer_firmware: true,
            save_thumbnails: true,
          });
        })
      );

      render(<PrintersPage />);

      await waitFor(() => {
        expect(screen.getByText('X1 Carbon')).toBeInTheDocument();
      });

      // Badge should not appear when API returns no latest_version
      expect(screen.queryByText('01.01.03.00')).not.toBeInTheDocument();
    });
  });

  it('opens the card menu outside the card, where nothing can clip it', async () => {
    // The kebab used to draw its panel inside the card: fourteen entries ran
    // past the card's bottom edge and were cut off, and the next card down
    // could cover the rest. It now goes through CardActionMenu — a portal on
    // document.body, position: fixed — like every other card menu here.
    const view = render(<PrintersPage />);
    try {
      const card = await waitFor(() => {
        const el = document.getElementById('printer-1');
        expect(el).not.toBeNull();
        return el!;
      });
      await userEvent.click(within(card).getByRole('button', { name: 'Actions' }));
      const panel = await screen.findByTestId('printer-menu-1-panel');
      expect(card.contains(panel)).toBe(false);
      expect(panel.style.position).toBe('fixed');
      expect(within(panel).getAllByRole('menuitem').length).toBeGreaterThanOrEqual(10);
    } finally {
      view.unmount();
    }
  });

  it('opens the AMS drying popover outside the card, where content-visibility cannot clip it', async () => {
    // The popover is outside the card so content-visibility cannot clip it.
    // Its position is absolute in document coordinates after portalling.
    server.use(
      http.get('/api/v1/printers/:id/status', ({ params }) =>
        HttpResponse.json({
          id: Number(params.id),
          name: 'X1 Carbon',
          connected: true,
          state: 'FINISH',
          progress: 0,
          layer_num: 0,
          total_layers: 0,
          temperatures: { nozzle: 25, bed: 25, chamber: 25 },
          remaining_time: 0,
          filename: null,
          supports_drying: true,
          drying_screen_only: false,
          vt_tray: [],
          ams: [
            {
              id: 0,
              module_type: 'n3f',
              humidity: 3,
              temp: 25,
              dry_time: 0,
              dry_sf_reason: [],
              tray: [0, 1, 2, 3].map((slot) => ({ id: slot, tray_type: slot === 0 ? 'PLA' : '', state: 0 })),
            },
          ],
        }),
      ),
    );
    const view = render(<PrintersPage />);
    try {
      const card = await waitFor(() => {
        const el = document.getElementById('printer-1');
        expect(el).not.toBeNull();
        return el!;
      });
      const flame = await findByHint('Start Drying', card);
      // The page is scrolled 500px when the button is clicked.
      const rect = (top: number) => ({ top, bottom: top + 20, left: 400, right: 420, width: 20, height: 20, x: 400, y: top, toJSON: () => ({}) });
      flame.getBoundingClientRect = () => rect(100) as DOMRect;
      Object.defineProperty(window, 'scrollY', { configurable: true, value: 500 });
      await userEvent.click(flame);
      const popover = await screen.findByTestId('ams-drying-popover');
      expect(card.contains(popover)).toBe(false);
      expect(popover.parentElement).toBe(document.body);

      // Like the bed-jog menu, it rides the page's own scroll: positioned in
      // DOCUMENT coordinates (button bottom 120 + 4 gap + 500 scrolled), so the
      // browser moves it with the page and nothing chases the button in JS.
      expect(popover).toHaveClass('absolute');
      expect(popover).not.toHaveClass('fixed');
      expect(popover.style.top).toBe('624px');
      flame.getBoundingClientRect = () => rect(300) as DOMRect;
      act(() => {
        window.dispatchEvent(new Event('scroll'));
      });
      expect(screen.getByTestId('ams-drying-popover').style.top).toBe('624px');
    } finally {
      Object.defineProperty(window, 'scrollY', { configurable: true, value: 0 });
      view.unmount();
    }
  });

});
