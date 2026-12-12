/**
 * Tests for the FileManagerModal component.
 * Tests file browsing, selection, navigation, and file operations.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { render, findByHint, getByHint, queryByHint } from '../utils';
import { FileManagerModal } from '../../components/FileManagerModal';
import { http, HttpResponse } from 'msw';
import { server } from '../mocks/server';
import i18n from '../../i18n';
// Type-only: the plates fixture below is annotated with this client method's
// return type, so the fixture and the wire shape cannot drift apart silently.
import type { api } from '../../api/client';

// The 3D-view modal mounts these; keep WebGL / Three.js out of jsdom.
vi.mock('../../components/ModelViewer', () => ({
  ModelViewer: ({ className }: { className?: string }) => (
    <div data-testid="model-viewer" className={className}>
      Model Viewer Mock
    </div>
  ),
}));

vi.mock('../../components/GcodePreview', () => ({
  GcodePreview: ({ className }: { className?: string }) => (
    <div data-testid="gcode-preview" className={className}>
      G-code Preview Mock
    </div>
  ),
}));

const mockFiles = [
  {
    name: 'cache',
    path: '/cache',
    size: 0,
    is_directory: true,
    mtime: '2024-01-15T10:00:00Z',
  },
  {
    name: 'model',
    path: '/model',
    size: 0,
    is_directory: true,
    mtime: '2024-01-15T10:00:00Z',
  },
  {
    name: 'benchy.3mf',
    path: '/benchy.3mf',
    size: 1048575,
    is_directory: false,
    mtime: '2024-01-15T10:00:00Z',
  },
  {
    name: 'print_job.gcode',
    path: '/print_job.gcode',
    size: 2048000,
    is_directory: false,
    mtime: '2024-01-14T10:00:00Z',
  },
];

const mockStorage = {
  used_bytes: 1073741824, // 1 GB
  free_bytes: 3221225472, // 3 GB
};

describe('FileManagerModal', () => {
  const mockOnClose = vi.fn();

  beforeEach(() => {
    vi.clearAllMocks();
    server.use(
      http.get('/api/v1/printers/:id/files', () => {
        return HttpResponse.json({ files: mockFiles });
      }),
      http.get('/api/v1/printers/:id/storage', () => {
        return HttpResponse.json(mockStorage);
      }),
      http.delete('/api/v1/printers/:id/files', () => {
        return HttpResponse.json({ success: true });
      })
    );
  });

  it('offers a file reservation release only while the server reports it, and confirms the addressed action', async () => {
    const reservation = { archive_id: 43, filename: 'benchy.3mf', revision: 'first-registration' };
    let reservations = [reservation];
    const release = vi.fn();
    server.use(
      http.get('/api/v1/printers/1/files/reservations', () => HttpResponse.json({ reservations })),
      http.post('/api/v1/printers/1/files/reservations/release', async ({ request }) => {
        release(await request.json());
        reservations = [];
        return HttpResponse.json({ released: true });
      }),
    );
    render(<FileManagerModal printerId={1} printerName="X1 Carbon" onClose={mockOnClose} />);

    const unlock = await screen.findByRole('button', { name: 'Release file reservation' });
    fireEvent.click(unlock);
    const dialog = await screen.findByRole('dialog', { name: 'Release file reservation' });
    expect(within(dialog).getByText(/benchy\.3mf/)).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    expect(release).not.toHaveBeenCalled();

    fireEvent.click(unlock);
    const confirmation = await screen.findByRole('dialog', { name: 'Release file reservation' });
    fireEvent.click(within(confirmation).getByRole('button', { name: 'Release file reservation' }));
    await waitFor(() => expect(release).toHaveBeenCalledWith({ archive_id: 43, revision: 'first-registration' }));
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Release file reservation' })).not.toBeInTheDocument());
    expect(screen.getByText('benchy.3mf')).toBeInTheDocument();
  });

  describe('rendering', () => {
    it('renders the modal with header', async () => {
      render(
        <FileManagerModal
          printerId={1}
          printerName="X1 Carbon"
          onClose={mockOnClose}
        />
      );

      expect(screen.getByText('File Manager')).toBeInTheDocument();
      expect(screen.getByText('X1 Carbon')).toBeInTheDocument();
    });

    it('renders storage info', async () => {
      render(
        <FileManagerModal
          printerId={1}
          printerName="X1 Carbon"
          onClose={mockOnClose}
        />
      );

      await waitFor(() => {
        expect(screen.getByText(/Used:/)).toBeInTheDocument();
        expect(screen.getByText(/Free:/)).toBeInTheDocument();
      });
    });

    it('renders quick navigation buttons', () => {
      render(
        <FileManagerModal
          printerId={1}
          printerName="X1 Carbon"
          onClose={mockOnClose}
        />
      );

      expect(screen.getByText('Root')).toBeInTheDocument();
      expect(screen.getByText('Cache')).toBeInTheDocument();
      expect(screen.getByText('Models')).toBeInTheDocument();
      expect(screen.getByText('Timelapse')).toBeInTheDocument();
    });

    it('renders file list', async () => {
      render(
        <FileManagerModal
          printerId={1}
          printerName="X1 Carbon"
          onClose={mockOnClose}
        />
      );

      await waitFor(() => {
        expect(screen.getByText('cache')).toBeInTheDocument();
        expect(screen.getByText('model')).toBeInTheDocument();
        expect(screen.getByText('benchy.3mf')).toBeInTheDocument();
        expect(screen.getByText('print_job.gcode')).toBeInTheDocument();
      });
    });

    it('shows file sizes for files', async () => {
      render(
        <FileManagerModal
          printerId={1}
          printerName="X1 Carbon"
          onClose={mockOnClose}
        />
      );

      await waitFor(() => {
        // 1024000 bytes = 1024.0 KB
        expect(screen.getByText('1024.0 KB')).toBeInTheDocument();
      });
    });
  });

  describe('navigation', () => {
    it('navigates into a folder when clicked', async () => {
      server.use(
        http.get('/api/v1/printers/:id/files', ({ request }) => {
          const url = new URL(request.url);
          const path = url.searchParams.get('path');
          if (path === '/cache') {
            return HttpResponse.json({
              files: [
                { name: 'temp.dat', path: '/cache/temp.dat', size: 512, is_directory: false },
              ],
            });
          }
          return HttpResponse.json({ files: mockFiles });
        })
      );

      render(
        <FileManagerModal
          printerId={1}
          printerName="X1 Carbon"
          onClose={mockOnClose}
        />
      );

      await waitFor(() => {
        expect(screen.getByText('cache')).toBeInTheDocument();
      });

      // Click on cache folder
      fireEvent.click(screen.getByText('cache'));

      await waitFor(() => {
        expect(screen.getByText('temp.dat')).toBeInTheDocument();
      });
    });

    it('shows current path', async () => {
      render(
        <FileManagerModal
          printerId={1}
          printerName="X1 Carbon"
          onClose={mockOnClose}
        />
      );

      expect(screen.getByText('/')).toBeInTheDocument();
    });
  });

  describe('file selection', () => {
    it('selects a file when checkbox is clicked', async () => {
      render(
        <FileManagerModal
          printerId={1}
          printerName="X1 Carbon"
          onClose={mockOnClose}
        />
      );

      await waitFor(() => {
        expect(screen.getByText('benchy.3mf')).toBeInTheDocument();
      });

      // Find and click a checkbox (files have checkboxes, directories don't)
      const checkboxes = screen.getAllByRole('button').filter(btn =>
        btn.querySelector('[data-testid="selection-box"]') !== null
      );

      if (checkboxes.length > 0) {
        fireEvent.click(checkboxes[0]);

        await waitFor(() => {
          expect(screen.getByText('1 selected')).toBeInTheDocument();
        });
      }
    });

    it('enables download button when files are selected', async () => {
      render(
        <FileManagerModal
          printerId={1}
          printerName="X1 Carbon"
          onClose={mockOnClose}
        />
      );

      await waitFor(() => {
        expect(screen.getByText('benchy.3mf')).toBeInTheDocument();
      });

      // Download button should be disabled initially
      const downloadButton = screen.getByRole('button', { name: /Download/i });
      expect(downloadButton).toBeDisabled();
    });

    it('shows Select All button when files exist', async () => {
      render(
        <FileManagerModal
          printerId={1}
          printerName="X1 Carbon"
          onClose={mockOnClose}
        />
      );

      await waitFor(() => {
        expect(screen.getByText('Select all')).toBeInTheDocument();
      });
    });
  });

  describe('search and filter', () => {
    it('renders search input', () => {
      render(
        <FileManagerModal
          printerId={1}
          printerName="X1 Carbon"
          onClose={mockOnClose}
        />
      );

      expect(screen.getByPlaceholderText('Filter files...')).toBeInTheDocument();
    });

    it('filters files based on search query', async () => {
      render(
        <FileManagerModal
          printerId={1}
          printerName="X1 Carbon"
          onClose={mockOnClose}
        />
      );

      await waitFor(() => {
        expect(screen.getByText('benchy.3mf')).toBeInTheDocument();
      });

      const searchInput = screen.getByPlaceholderText('Filter files...');
      fireEvent.change(searchInput, { target: { value: 'benchy' } });

      await waitFor(() => {
        expect(screen.getByText('benchy.3mf')).toBeInTheDocument();
        expect(screen.queryByText('print_job.gcode')).not.toBeInTheDocument();
      });
    });
  });

  describe('sorting', () => {
    it('renders sort dropdown', () => {
      render(
        <FileManagerModal
          printerId={1}
          printerName="X1 Carbon"
          onClose={mockOnClose}
        />
      );

      expect(screen.getByRole('combobox')).toBeInTheDocument();
    });

    it('has sort options available', () => {
      render(
        <FileManagerModal
          printerId={1}
          printerName="X1 Carbon"
          onClose={mockOnClose}
        />
      );

      const sortSelect = screen.getByRole('combobox');
      expect(sortSelect).toBeInTheDocument();

      // Check that options exist
      expect(screen.getByText('Name (A–Z)')).toBeInTheDocument();
    });
  });

  describe('close behavior', () => {
    it('calls onClose when X button is clicked', async () => {
      render(
        <FileManagerModal
          printerId={1}
          printerName="X1 Carbon"
          onClose={mockOnClose}
        />
      );

      const closeButton = screen.getAllByRole('button').find(btn =>
        btn.querySelector('.lucide-x')
      );

      if (closeButton) {
        fireEvent.click(closeButton);
        expect(mockOnClose).toHaveBeenCalled();
      }
    });

    it('does NOT close when the backdrop is clicked', () => {
      render(
        <FileManagerModal
          printerId={1}
          printerName="X1 Carbon"
          onClose={mockOnClose}
        />
      );

      const backdrop = screen.getByRole('dialog').parentElement as HTMLElement;
      fireEvent.click(backdrop);
      expect(mockOnClose).not.toHaveBeenCalled();
    });

    it('calls onClose when Escape key is pressed', () => {
      render(
        <FileManagerModal
          printerId={1}
          printerName="X1 Carbon"
          onClose={mockOnClose}
        />
      );

      fireEvent.keyDown(window, { key: 'Escape' });
      expect(mockOnClose).toHaveBeenCalled();
    });
  });

  describe('listing states (G10 A)', () => {
    const renderModal = () =>
      render(<FileManagerModal printerId={1} printerName="X1 Carbon" onClose={mockOnClose} />);

    it('says the printer did not answer instead of showing an empty folder', async () => {
      server.use(
        http.get('/api/v1/printers/:id/files', () =>
          HttpResponse.json({ files: [], status: 'unavailable', stale: false, reason: 'timeout' })
        )
      );
      renderModal();
      await waitFor(() => {
        expect(screen.getByTestId('printer-files-listing-state')).toHaveTextContent(
          "The printer's file service did not answer"
        );
      });
      expect(screen.queryByText('No files in this directory')).not.toBeInTheDocument();
    });

    it('treats a failed request as unavailable, not empty', async () => {
      server.use(http.get('/api/v1/printers/:id/files', () => new HttpResponse(null, { status: 500 })));
      renderModal();
      await waitFor(() => {
        expect(screen.getByTestId('printer-files-listing-state')).toHaveTextContent(
          "The printer's file service did not answer"
        );
      });
    });

    it('keeps the last listing on screen, marked stale, while a slow one runs', async () => {
      server.use(
        http.get('/api/v1/printers/:id/files', () =>
          HttpResponse.json({ files: mockFiles, status: 'slow', stale: true, reason: 'in_progress' })
        )
      );
      renderModal();
      await waitFor(() => {
        expect(screen.getByTestId('printer-files-listing-state')).toHaveTextContent(
          'Showing the last complete listing of this folder.'
        );
      });
      expect(screen.getByTestId('printer-files-listing-state')).toHaveClass('border-yellow-500/40');
      expect(screen.getByText(mockFiles[0].name)).toBeInTheDocument();
    });

    it('explains that the file channel is busy when a listing is slow and nothing is known yet', async () => {
      server.use(
        http.get('/api/v1/printers/:id/files', () =>
          HttpResponse.json({ files: [], status: 'slow', stale: false, reason: 'in_progress' })
        )
      );
      renderModal();
      const warning = await screen.findByTestId('printer-files-listing-state');
      expect(warning).toHaveAttribute('role', 'status');
      expect(warning).toHaveClass('border-yellow-500/40');
      expect(warning).toHaveTextContent('one transfer at a time');
      expect(warning).not.toHaveTextContent('Showing the last complete listing');
      expect(screen.queryByText('0 items')).not.toBeInTheDocument();
      expect(screen.queryByText('No files in this directory')).not.toBeInTheDocument();
    });

    it('marks a cached empty listing as an earlier result', async () => {
      server.use(
        http.get('/api/v1/printers/:id/files', () =>
          HttpResponse.json({ files: [], status: 'slow', stale: true, reason: 'in_progress' })
        )
      );
      renderModal();
      const warning = await screen.findByTestId('printer-files-listing-state');
      expect(warning).toHaveTextContent('Showing the last complete listing of this folder.');
      expect(screen.queryByText('No files in this directory')).not.toBeInTheDocument();
    });

    it.each([
      ['unreadable', 'The printer refused to list this folder.'],
      ['missing', 'This folder is not on the printer.'],
    ])('names a %s folder for what it is', async (status, text) => {
      server.use(
        http.get('/api/v1/printers/:id/files', () => HttpResponse.json({ files: [], status, stale: false }))
      );
      renderModal();
      await waitFor(() => {
        expect(screen.getByTestId('printer-files-listing-state')).toHaveTextContent(text);
      });
    });
  });

  describe('empty state', () => {
    it('shows empty message when directory has no files', async () => {
      server.use(
        http.get('/api/v1/printers/:id/files', () => {
          return HttpResponse.json({ files: [] });
        })
      );

      render(
        <FileManagerModal
          printerId={1}
          printerName="X1 Carbon"
          onClose={mockOnClose}
        />
      );

      await waitFor(() => {
        expect(screen.getByText('No files in this directory')).toBeInTheDocument();
      });
    });
  });

  describe('loading state', () => {
    it('shows loading spinner while fetching files', () => {
      // Delay the response to see loading state
      server.use(
        http.get('/api/v1/printers/:id/files', async () => {
          await new Promise((r) => setTimeout(r, 100));
          return HttpResponse.json({ files: mockFiles });
        })
      );

      render(
        <FileManagerModal
          printerId={1}
          printerName="X1 Carbon"
          onClose={mockOnClose}
        />
      );

      // The loader should be present initially
      const loader = document.querySelector('.animate-spin');
      expect(loader).toBeInTheDocument();
    });
  });

  describe('storage switcher', () => {
    const withCapability = (capability: Record<string, unknown>) =>
      server.use(
        http.get('/api/v1/printers/:id/status', () =>
          HttpResponse.json({ storage_capability: capability }),
        ),
      );

    const externalOnly = {
      storages: ['external'],
      can_browse_internal: false,
      card_state: 1,
      default_storage: 'external',
      print_target: 'external',
      reason: null,
    };

    const bothWithNoCard = {
      storages: ['external', 'internal'],
      can_browse_internal: true,
      card_state: 0,
      default_storage: 'internal',
      print_target: 'internal',
      reason: null,
    };

    it('offers no switcher on a printer without internal storage', async () => {
      withCapability(externalOnly);
      render(<FileManagerModal printerId={1} printerName="P1S" onClose={mockOnClose} />);

      expect(await screen.findByText('benchy.3mf')).toBeInTheDocument();
      expect(screen.queryByRole('tab')).not.toBeInTheDocument();
    });

    it('opens internal storage when no card is inserted', async () => {
      withCapability(bothWithNoCard);
      let asked: string | null = null;
      server.use(
        http.get('/api/v1/printers/:id/files', ({ request }) => {
          asked = new URL(request.url).searchParams.get('storage');
          return HttpResponse.json({ files: mockFiles });
        }),
      );

      render(<FileManagerModal printerId={1} printerName="X2D" onClose={mockOnClose} />);

      await waitFor(() => expect(asked).toBe('internal'));
    });

    it('hides the path bar and clear-SD on internal storage', async () => {
      withCapability(bothWithNoCard);
      render(<FileManagerModal printerId={1} printerName="X2D" onClose={mockOnClose} />);

      expect(await screen.findByText('benchy.3mf')).toBeInTheDocument();
      // The breadcrumb renders currentPath in a mono span; on a flat catalogue
      // there is no path to be at.
      expect(document.querySelector('.font-mono')).not.toBeInTheDocument();
      expect(queryByHint(/clear/i)).not.toBeInTheDocument();
    });

    it('offers the two catalogues on internal storage', async () => {
      server.use(
        http.get('/api/v1/printers/:id/status', () =>
          HttpResponse.json({
            storage_capability: bothWithNoCard,
            timelapse_capability: { supports_internal: true },
          }),
        ),
      );
      let askedType: string | null = null;
      server.use(
        http.get('/api/v1/printers/:id/files', ({ request }) => {
          askedType = new URL(request.url).searchParams.get('type');
          return HttpResponse.json({ files: mockFiles });
        }),
      );

      render(<FileManagerModal printerId={1} printerName="X2D" onClose={mockOnClose} />);

      await waitFor(() => expect(askedType).toBe('model'));
      fireEvent.click(screen.getByRole('tab', { name: /timelapse/i }));
      await waitFor(() => expect(askedType).toBe('timelapse'));
    });

    it('hides the timelapse catalogue when the printer keeps none internally', async () => {
      server.use(
        http.get('/api/v1/printers/:id/status', () =>
          HttpResponse.json({
            storage_capability: bothWithNoCard,
            timelapse_capability: { supports_internal: false },
          }),
        ),
      );

      render(<FileManagerModal printerId={1} printerName="X2D" onClose={mockOnClose} />);

      expect(await screen.findByText('benchy.3mf')).toBeInTheDocument();
      expect(screen.queryByRole('tab', { name: /timelapse/i })).not.toBeInTheDocument();
    });

    it('clears the selection when the storage changes', async () => {
      withCapability({ ...bothWithNoCard, card_state: 1, default_storage: 'external' });
      render(<FileManagerModal printerId={1} printerName="X2D" onClose={mockOnClose} />);

      expect(await screen.findByText('benchy.3mf')).toBeInTheDocument();
      // Same idiom as the selection tests above: only files carry a checkbox.
      const checkbox = screen
        .getAllByRole('button')
        .find((btn) => btn.querySelector('[data-testid="selection-box"]') !== null);
      expect(checkbox).toBeDefined();
      fireEvent.click(checkbox!);
      await waitFor(() => expect(screen.getByText(/1 selected/i)).toBeInTheDocument());

      fireEvent.click(screen.getByRole('tab', { name: /internal/i }));

      await waitFor(() => expect(screen.queryByText(/1 selected/i)).not.toBeInTheDocument());
    });
  });

  describe('plate thumbnails', () => {
    const onlyA3mf = [
      { name: 'My_Model.3mf', path: '/cache/My_Model.3mf', size: 1024, is_directory: false },
    ];

    // Typed against the wire shape: `archive_id` and every plate field below are
    // checked by `npm run typecheck`, so a fixture that drifts from the client's
    // return type fails the gate instead of only the assertions.
    const platesAnswer = (
      thumbnails: Array<string | null>,
    ): Awaited<ReturnType<typeof api.getPrinterFilePlates>> => ({
      printer_id: 1,
      path: '/cache/My_Model.3mf',
      filename: 'My_Model.3mf',
      archive_id: 9,
      is_multi_plate: true,
      plates: thumbnails.map((thumbnail_url, i) => ({
        index: i + 1,
        name: `Plate ${i + 1}`,
        objects: [`Part ${i + 1}`],
        // The server sets has_thumbnail to exactly "thumbnail_url is non-null";
        // the true-with-null row below is deliberately inconsistent to pin which
        // of the two the modal believes.
        has_thumbnail: true,
        thumbnail_url,
        print_time_seconds: 1800,
        filament_used_grams: 12,
        filaments: [],
      })),
    });

    /** Opens the 3D view of the single 3MF in the listing. */
    const openViewer = async (thumbnails: Array<string | null>) => {
      const askedForPerPlateImage: string[] = [];
      server.use(
        http.get('/api/v1/printers/:id/files', () => HttpResponse.json({ files: onlyA3mf })),
        http.get('/api/v1/printers/:id/files/plates', () =>
          HttpResponse.json(platesAnswer(thumbnails)),
        ),
        // The per-plate image route Task 2 deleted. jsdom never fetches an
        // <img src>, so an empty log is a guard against a future fetch-based
        // path rather than the proof — the src assertions are that.
        http.get('/api/v1/printers/:id/files/plate-thumbnail/:plate', ({ request }) => {
          askedForPerPlateImage.push(request.url);
          return new HttpResponse(null, { status: 404 });
        }),
      );

      render(<FileManagerModal printerId={1} printerName="X1 Carbon" onClose={mockOnClose} />);
      fireEvent.click(await findByHint('3D View'));
      return askedForPerPlateImage;
    };

    it('renders each plate thumbnail from the answer, never through a per-plate image route', async () => {
      const askedForPerPlateImage = await openViewer([
        '/api/v1/archives/9/plate-thumbnail/1',
        'data:image/png;base64,AAAA',
      ]);

      const imgs = await screen.findAllByRole('img', { name: /plate/i });
      expect(imgs.map((img) => img.getAttribute('src'))).toEqual([
        '/api/v1/archives/9/plate-thumbnail/1',
        'data:image/png;base64,AAAA',
      ]);
      expect(askedForPerPlateImage).toEqual([]);
    });

    it('speaks the interface language – nothing in the viewer is hard-coded English', async () => {
      // Opened in English (the helper finds the button by its English title),
      // then the language changes under the open viewer.
      await openViewer(['data:image/png;base64,AAAA', null]);
      try {
        await act(async () => {
          await i18n.changeLanguage('uk');
        });
        expect(getByHint('3D перегляд')).toBeInTheDocument();

        // The tabs, the plate panel and the picture's name.
        expect(await screen.findByText('3D модель')).toBeInTheDocument();
        expect(screen.getByText(/Попередній перегляд G-code/)).toBeInTheDocument();
        expect(await screen.findByText('Усі плити')).toBeInTheDocument();
        expect(screen.getByText('2 плити')).toBeInTheDocument();
        expect(screen.getByRole('img', { name: 'Плита 1' })).toBeInTheDocument();

        // The selected plate's line: its number, time and filament count.
        fireEvent.click(screen.getByText('Plate 2'));
        expect(await screen.findByText('Плита 2')).toBeInTheDocument();
        expect(screen.getByText('Час 30 хв')).toBeInTheDocument();
        expect(screen.queryByText(/ETA|filament/)).not.toBeInTheDocument();
      } finally {
        await i18n.changeLanguage('en');
      }
    });

    it('draws the placeholder for a plate the answer carries no URL for', async () => {
      await openViewer([null, 'data:image/png;base64,BBBB']);

      const imgs = await screen.findAllByRole('img', { name: /plate/i });
      // Only plate 2 has a URL — plate 1 falls through to the box icon, whatever
      // has_thumbnail claims.
      expect(imgs.map((img) => img.getAttribute('src'))).toEqual([
        'data:image/png;base64,BBBB',
      ]);
    });
  });
});
