/**
 * Tests for the FileManagerPage component.
 */

import { describe, it, expect, beforeEach } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { render, getByHint } from '../utils';
import { FileManagerPage } from '../../pages/FileManagerPage';
import { http, HttpResponse } from 'msw';
import { server } from '../mocks/server';
import { openInSlicer } from '../../utils/slicer';

vi.mock('../../utils/slicer', async () => {
  const actual = await vi.importActual<Record<string, unknown>>('../../utils/slicer');
  return { ...actual, openInSlicer: vi.fn() };
});

// Mock data
const mockFolders = [
  {
    id: 1,
    name: 'Functional Parts',
    parent_id: null,
    file_count: 5,
    products: [],
    children: [
      {
        id: 2,
        name: 'Brackets',
        parent_id: 1,
        file_count: 3,
        products: [],
        children: [],
      },
    ],
  },
  {
    id: 3,
    name: 'Art Projects',
    parent_id: null,
    file_count: 2,
    // m158: folders link to PRODUCTS; the chip row reads `products` only.
    // ⚠️ TWO of them, so the chip's tooltip has something to join — with one
    // product `join(', ')` is indistinguishable from `products[0].name`.
    products: [
      { id: 1, name: 'My Art Product', is_active: true },
      { id: 2, name: 'Retired Sculpture', is_active: false },
    ],
    children: [],
  },
];

// Composite tag arrays mirror what the m036 backfill emits — the new
// FileManager predicates (``isPrintable`` / ``isSliceable``) read ``file_tags``,
// not filename suffixes, so the test mocks have to carry the same shape the
// API ships.
const mockFiles = [
  {
    id: 1,
    filename: 'benchy.gcode.3mf',
    file_path: '/library/benchy.gcode.3mf',
    file_size: 1048576,
    file_type: 'gcode',
    file_tags: ['gcode', '3mf', 'sliced'],
    product_ids: [],
    folder_id: null,
    thumbnail_path: '/thumbnails/1.png',
    print_name: 'Benchy',
    print_time_seconds: 3600,
    duplicate_count: 0,
    created_at: '2024-01-01T00:00:00Z',
  },
  {
    id: 2,
    filename: 'bracket.stl',
    file_path: '/library/bracket.stl',
    file_size: 524288,
    file_type: 'stl',
    file_tags: ['stl', 'geometry'],
    product_ids: [],
    folder_id: null,
    thumbnail_path: null,
    print_name: null,
    print_time_seconds: null,
    duplicate_count: 2,
    created_at: '2024-01-02T00:00:00Z',
  },
  {
    id: 3,
    filename: 'cube.gcode.3mf',
    file_path: '/library/cube.gcode.3mf',
    file_size: 2048576,
    file_type: 'gcode',
    file_tags: ['gcode', '3mf', 'sliced'],
    product_ids: [],
    folder_id: null,
    thumbnail_path: '/thumbnails/3.png',
    print_name: 'Cube',
    print_time_seconds: 1800,
    duplicate_count: 0,
    created_at: '2024-01-03T00:00:00Z',
  },
];

const mockStats = {
  total_files: 10,
  total_folders: 3,
  total_size_bytes: 104857600,
  disk_free_bytes: 10737418240,
  disk_total_bytes: 107374182400,
};

describe('FileManagerPage', () => {
  beforeEach(() => {
    // Clear localStorage to ensure consistent view mode
    localStorage.clear();
    window.history.replaceState({}, '', '/files');

    server.use(
      http.get('/api/v1/library/folders', () => {
        return HttpResponse.json(mockFolders);
      }),
      http.get('/api/v1/library/files', () => {
        // Server-driven (task 2, 2026-08-29): FileManagerPage always sends
        // `page`, so the endpoint answers with the {items, meta} envelope.
        return HttpResponse.json({
          items: mockFiles,
          meta: { total: mockFiles.length, current_page: 1, per_page: 50, last_page: 1 },
        });
      }),
      http.get('/api/v1/library/stats', () => {
        return HttpResponse.json(mockStats);
      }),
      http.get('/api/v1/settings/ui-preferences', () => {
        return HttpResponse.json({
          check_updates: false,
          check_printer_firmware: false,
          library_disk_warning_gb: 5,
        });
      }),
      http.post('/api/v1/library/folders', async ({ request }) => {
        const body = await request.json() as { name: string };
        return HttpResponse.json({ id: 4, name: body.name, parent_id: null, children: [] });
      }),
      http.delete('/api/v1/library/folders/:id', () => {
        return HttpResponse.json({ success: true });
      }),
      http.delete('/api/v1/library/files/:id', () => {
        return HttpResponse.json({ success: true });
      }),
      http.post('/api/v1/library/files/move', () => {
        return HttpResponse.json({ success: true });
      }),
      http.post('/api/v1/library/files/add-to-queue', () => {
        return HttpResponse.json({ added: [{ file_id: 1, queue_id: 1 }], errors: [] });
      }),
      http.get('/api/v1/projects/', () => {
        return HttpResponse.json([{ id: 1, name: 'Test Project', color: '#00ae42' }]);
      }),
    );
  });

  describe('All Files recursive listing (#1499 + toggle)', () => {
    it('defaults to include_root=true (root-only) when the recursive setting is off', async () => {
      // Default settings omit library_all_files_recursive (→ false), so
      // "All Files" keeps the pre-#1499 behaviour: only root-level files.
      let capturedIncludeRoot: string | null = null;
      server.use(
        http.get('/api/v1/library/files', ({ request }) => {
          capturedIncludeRoot = new URL(request.url).searchParams.get('include_root');
          return HttpResponse.json({
            items: mockFiles,
            meta: { total: mockFiles.length, current_page: 1, per_page: 50, last_page: 1 },
          });
        }),
      );

      render(<FileManagerPage />);

      await waitFor(() => expect(capturedIncludeRoot).toBe('true'));
    });

    it('requests include_root=false and shows nested files when the recursive setting is on', async () => {
      let capturedIncludeRoot: string | null = null;
      server.use(
        http.get('/api/v1/settings/ui-preferences', () =>
          HttpResponse.json({
            check_updates: false,
            check_printer_firmware: false,
            library_disk_warning_gb: 5,
            library_all_files_recursive: true,
          }),
        ),
        http.get('/api/v1/library/files', ({ request }) => {
          capturedIncludeRoot = new URL(request.url).searchParams.get('include_root');
          // A library where the only file lives inside a subfolder — under
          // include_root=true this would render empty.
          const items = [
            { ...mockFiles[0], id: 99, filename: 'nested-only.3mf', folder_id: 2, print_name: null },
          ];
          return HttpResponse.json({
            items,
            meta: { total: items.length, current_page: 1, per_page: 50, last_page: 1 },
          });
        }),
      );

      render(<FileManagerPage />);

      await waitFor(() => expect(capturedIncludeRoot).toBe('false'));
      expect(await screen.findByText('nested-only.3mf')).toBeInTheDocument();
    });
  });

  describe('rendering', () => {
    it('renders the page title', async () => {
      render(<FileManagerPage />);

      await waitFor(() => {
        expect(screen.getByText('File Manager')).toBeInTheDocument();
      });
    });

    it('renders the page description', async () => {
      render(<FileManagerPage />);

      await waitFor(() => {
        expect(screen.getByText('Organize and manage your print files')).toBeInTheDocument();
      });
    });

    it('shows New Folder button', async () => {
      render(<FileManagerPage />);

      await waitFor(() => {
        expect(screen.getByText('New Folder')).toBeInTheDocument();
      });
    });

    it('shows Upload button', async () => {
      render(<FileManagerPage />);

      await waitFor(() => {
        expect(screen.getByText('Upload')).toBeInTheDocument();
      });
    });
  });

  describe('stats display', () => {
    it('shows file count', async () => {
      render(<FileManagerPage />);

      await waitFor(() => {
        expect(screen.getByText('Files:')).toBeInTheDocument();
        expect(screen.getByText('10')).toBeInTheDocument();
      });
    });

    it('shows folder count', async () => {
      render(<FileManagerPage />);

      await waitFor(() => {
        expect(screen.getByText('Folders:')).toBeInTheDocument();
        // Folder count appears multiple places, just verify the label is present
        const foldersLabel = screen.getByText('Folders:');
        expect(foldersLabel.nextElementSibling?.textContent).toBe('3');
      });
    });

    it('shows total size', async () => {
      render(<FileManagerPage />);

      await waitFor(() => {
        expect(screen.getByText('Size:')).toBeInTheDocument();
        expect(screen.getByText('100.0 MB')).toBeInTheDocument();
      });
    });

    it('shows free space', async () => {
      render(<FileManagerPage />);

      await waitFor(() => {
        expect(screen.getByText('Free:')).toBeInTheDocument();
      });
    });
  });

  describe('folder sidebar', () => {
    it('shows the Internal root', async () => {
      render(<FileManagerPage />);

      await waitFor(() => {
        expect(screen.getByText('Internal')).toBeInTheDocument();
      });
    });

    it('shows folder tree', async () => {
      render(<FileManagerPage />);

      await waitFor(() => {
        expect(screen.getByText('Functional Parts')).toBeInTheDocument();
        expect(screen.getByText('Art Projects')).toBeInTheDocument();
      });
    });

    it('shows only root folders by default', async () => {
      server.use(
        http.get('/api/v1/library/folders', () => HttpResponse.json([
          {
            ...mockFolders[0],
            children: [{
              ...mockFolders[0].children[0],
              children: [{
                id: 4,
                name: 'Mounting Plates',
                parent_id: 2,
                file_count: 0,
                products: [],
                children: [],
              }],
            }],
          },
        ])),
      );
      render(<FileManagerPage />);

      expect(await screen.findByText('Functional Parts')).toBeInTheDocument();
      expect(screen.queryByText('Brackets')).not.toBeInTheDocument();
    });

    it('opens the ancestor chain for a folder selected by deep-link', async () => {
      window.history.replaceState({}, '', '/files?folder=4');
      server.use(
        http.get('/api/v1/library/folders', () => HttpResponse.json([
          {
            ...mockFolders[0],
            children: [{
              ...mockFolders[0].children[0],
              children: [{
                id: 4,
                name: 'Mounting Plates',
                parent_id: 2,
                file_count: 0,
                products: [],
                children: [],
              }],
            }],
          },
        ])),
      );

      render(<FileManagerPage />);

      expect(await screen.findByText('Mounting Plates')).toBeInTheDocument();
    });

    it('shows linked folder indicator', async () => {
      render(<FileManagerPage />);

      await waitFor(() => {
        // Art Projects is the one folder linked to a product.
        expect(screen.getByText('Art Projects')).toBeInTheDocument();
      });
    });

    it('names the products a folder is linked to in the chip tooltip', async () => {
      // The chip is an icon and a count — the NAMES are only in its `title`,
      // and they are the whole reason the chip is worth hovering. A product
      // that has left the catalog is named there too: the link is a fact about
      // the folder, not an offer to make one.
      render(<FileManagerPage />);

      const row = (await screen.findByText('Art Projects')).closest('div') as HTMLElement;
      const chip = getByHint('My Art Product, Retired Sculpture', row);
      expect(chip).toBeInTheDocument();
      // ...and the count beside it, because two names do not fit the row.
      expect(within(chip).getByText('×2')).toBeInTheDocument();
    });
  });

  describe('file display', () => {
    it('shows files in grid', async () => {
      render(<FileManagerPage />);

      await waitFor(() => {
        expect(screen.getByText('Benchy')).toBeInTheDocument();
      });
    });

    it('shows file type badges', async () => {
      render(<FileManagerPage />);

      await waitFor(() => {
        // File type badges show uppercase type
        expect(screen.getAllByText('3MF').length).toBeGreaterThan(0);
        expect(screen.getAllByText('STL').length).toBeGreaterThan(0);
      });
    });

    it('shows duplicate badge', async () => {
      render(<FileManagerPage />);

      await waitFor(() => {
        // Duplicate badge shows count, there may be multiple "2"s on the page
        // so we check that at least one element with "2" exists
        const elements = screen.getAllByText('2');
        expect(elements.length).toBeGreaterThan(0);
      });
    });
  });

  describe('view modes', () => {
    it('has grid view button', async () => {
      render(<FileManagerPage />);

      await waitFor(() => {
        expect(screen.getByRole('button', { name: 'Cards' })).toBeInTheDocument();
      });
    });

    it('has list view button', async () => {
      render(<FileManagerPage />);

      await waitFor(() => {
        expect(screen.getByRole('button', { name: 'List' })).toBeInTheDocument();
      });
    });

    it('can switch to list view', async () => {
      const user = userEvent.setup();
      render(<FileManagerPage />);

      // Wait for files to load first
      await waitFor(() => {
        expect(screen.getByText('Benchy')).toBeInTheDocument();
      });

      // Both view mode buttons should be present and clickable
      const gridButton = screen.getByRole('button', { name: 'Cards' });
      const listButton = screen.getByRole('button', { name: 'List' });

      expect(gridButton).toBeInTheDocument();
      expect(listButton).toBeInTheDocument();

      // Click list view button - verify no errors occur
      await user.click(listButton);
      expect(listButton).toHaveAttribute('aria-pressed', 'true');

      // Clicking grid button should also work
      await user.click(gridButton);
      expect(gridButton).toHaveAttribute('aria-pressed', 'true');

      // Verify files are still displayed after toggling
      expect(screen.getByText('Benchy')).toBeInTheDocument();
    });
  });

  describe('search and filter', () => {
    it('keeps the active query and filters when the mobile panels are collapsed', async () => {
      const user = userEvent.setup();
      render(<FileManagerPage />);
      const searchToggle = await screen.findByRole('button', { name: 'Search' });
      await user.click(searchToggle);
      const search = screen.getByPlaceholderText('Search files...');
      expect(search).toHaveFocus();
      await user.type(search, 'benchy');
      await user.click(searchToggle);
      expect(searchToggle).toHaveAttribute('aria-expanded', 'false');
      await user.click(screen.getByRole('button', { name: 'Search: benchy' }));
      expect(search).toHaveValue('benchy');

      const filtersToggle = screen.getByRole('button', { name: 'Filters' });
      await user.click(filtersToggle);
      const typeFilter = screen.getByRole('option', { name: 'STL' }).closest('select')!;
      await user.selectOptions(typeFilter, 'stl');
      await user.click(filtersToggle);
      expect(filtersToggle).toHaveAttribute('aria-expanded', 'false');
      expect(filtersToggle).toHaveTextContent('1');
      expect(typeFilter).toHaveValue('stl');
      await user.click(screen.getByRole('button', { name: 'Clear filters' }));
      expect(search).toHaveValue('');
      expect(typeFilter).toHaveValue('all');
    });

    it('keeps disabled explanations in the mobile actions menu', async () => {
      server.use(http.get('/api/v1/auth/me', () => HttpResponse.json({ id: 2, username: 'reader', role: 'user', is_active: true, is_admin: false, groups: [], permissions: ['library:read_all'], created_at: '2026-01-01T00:00:00Z' })));
      const user = userEvent.setup(); render(<FileManagerPage />); await screen.findByText('Benchy');
      const desktopFolder = screen.getByRole('button', { name: 'New Folder' });
      await waitFor(() => expect(desktopFolder).toBeDisabled());
      await user.click(screen.getByRole('button', { name: 'More library actions' }));
      const menu = screen.getByRole('menu');
      expect(within(menu).getByRole('menuitem', { name: 'New Folder' })).toHaveAttribute('data-hint', desktopFolder.dataset.hint);
      expect(within(menu).getByRole('menuitem', { name: 'Generate Thumbnails' })).toHaveAttribute('data-hint', 'You do not have permission to generate thumbnails');
    });

    it('explains the external-root restriction in the mobile menu', async () => {
      server.use(http.get('/api/v1/library/folders', () => HttpResponse.json([{ ...mockFolders[0], is_external: true }])));
      const user = userEvent.setup(); render(<FileManagerPage />); await screen.findByText('Benchy');
      await user.click(screen.getByText('External'));
      const desktop = screen.getByRole('button', { name: 'New Folder' }); expect(desktop).toBeDisabled();
      expect(desktop.dataset.hint).not.toBe('');
      await user.click(screen.getByRole('button', { name: 'More library actions' }));
      expect(within(screen.getByRole('menu')).getByRole('menuitem', { name: 'New Folder' })).toHaveAttribute('data-hint', desktop.dataset.hint);
    });

    it('shows the same trash count in the mobile menu', async () => {
      server.use(http.get('/api/v1/library/trash', () => HttpResponse.json({ items: [], total: 17, page: 1, per_page: 0 })));
      const user = userEvent.setup(); render(<FileManagerPage />); await screen.findByText('Benchy');
      await user.click(screen.getByRole('button', { name: 'More library actions' }));
      expect(await within(screen.getByRole('menu')).findByRole('menuitem', { name: /Trash.*17/ })).toBeInTheDocument();
    });

    it.each([false, true])('matches the rem breakpoint and restores focus after rotation (desktop=%s)', async (finishWide) => {
      const real = window.matchMedia;
      const listeners = new Set<() => void>(); let wide = false;
      const mql = { get matches() { return wide; }, media: '(min-width: 40rem)', addEventListener: (_: string, fn: () => void) => listeners.add(fn), removeEventListener: (_: string, fn: () => void) => listeners.delete(fn) } as unknown as MediaQueryList;
      const media = vi.fn((query: string) => query === '(min-width: 40rem)' ? mql : real(query));
      vi.stubGlobal('matchMedia', media);
      try {
        const user = userEvent.setup(); render(<FileManagerPage />); await screen.findByText('Benchy');
        const original = screen.getByRole('button', { name: 'More library actions' });
        await user.click(original);
        await user.click(within(screen.getByRole('menu')).getByRole('menuitem', { name: 'New Folder' }));
        await screen.findByRole('dialog');
        wide = true; listeners.forEach(fn => fn());
        wide = finishWide; listeners.forEach(fn => fn());
        await waitFor(() => expect(screen.getByRole('button', { name: 'More library actions' })).not.toBe(original));
        await user.keyboard('{Escape}');
        await waitFor(() => expect(screen.getByRole('button', { name: finishWide ? 'New Folder' : 'More library actions' })).toHaveFocus());
        expect(media).toHaveBeenCalledWith('(min-width: 40rem)');
      } finally { vi.stubGlobal('matchMedia', real); }
    });

    it('offers selection through the mobile actions menu and returns focus on Escape', async () => {
      const user = userEvent.setup();
      render(<FileManagerPage />);
      await screen.findByText('Benchy');
      const trigger = screen.getByRole('button', { name: 'More library actions' });
      await user.click(trigger);
      const menu = screen.getByRole('menu');
      expect(within(menu).getByRole('menuitem', { name: 'New Folder' })).toBeInTheDocument();
      await user.keyboard('{Escape}');
      expect(trigger).toHaveFocus();
      expect(screen.queryByRole('menu')).not.toBeInTheDocument();
      await user.click(trigger);
      await user.click(within(screen.getByRole('menu')).getByRole('menuitem', { name: 'Select All' }));
      expect(screen.queryByRole('menu')).not.toBeInTheDocument();
      expect(screen.getByText(/3 selected/i)).toBeInTheDocument();
    });

    it('has search input', async () => {
      render(<FileManagerPage />);

      await waitFor(() => {
        expect(screen.getByPlaceholderText('Search files...')).toBeInTheDocument();
      });
    });

    it('clears the search query from the input control', async () => {
      const user = userEvent.setup();
      render(<FileManagerPage />);

      const search = await screen.findByPlaceholderText('Search files...');
      await user.type(search, 'benchy');
      await user.click(screen.getByRole('button', { name: 'Clear' }));

      expect(search).toHaveValue('');
    });

    it('searches the whole library by default and can be scoped to the selected folder', async () => {
      const user = userEvent.setup();
      let searchParams: URLSearchParams | null = null;
      window.history.replaceState({}, '', '/files?folder=1');
      server.use(
        http.get('/api/v1/library/files', ({ request }) => {
          const params = new URL(request.url).searchParams;
          if (params.get('q') === 'benchy') searchParams = params;
          return HttpResponse.json({
            items: mockFiles,
            meta: { total: mockFiles.length, current_page: 1, per_page: 50, last_page: 1 },
          });
        }),
      );
      render(<FileManagerPage />);

      await user.type(await screen.findByPlaceholderText('Search files...'), 'benchy');
      await waitFor(() => {
        expect(searchParams?.get('folder_id')).toBeNull();
        expect(searchParams?.get('include_root')).toBe('false');
        expect(searchParams?.get('internal_only')).toBeNull();
        expect(searchParams?.get('external_only')).toBeNull();
      });

      await user.click(screen.getByRole('button', { name: 'This folder and subfolders' }));
      await waitFor(() => {
        expect(searchParams?.get('folder_id')).toBe('1');
        expect(searchParams?.get('recursive')).toBe('true');
        expect(searchParams?.get('folder_scope')).toBe('true');
      });
    });

    it('has type filter', async () => {
      render(<FileManagerPage />);

      await waitFor(() => {
        expect(screen.getByText('All types')).toBeInTheDocument();
      });
    });

    it('offers a type present only on this page even when it is outside the common list', async () => {
      // `file_type` is an OPEN set (`detect_file_type` returns any extension
      // verbatim) — a MakerWorld ZIP's `instructions.pdf` is exactly the kind
      // of oddball type the common hardcoded list was never going to carry,
      // so the dropdown has to union it in from what this page actually has.
      server.use(
        http.get('/api/v1/library/files', () => {
          const items = [
            ...mockFiles,
            { ...mockFiles[0], id: 99, filename: 'instructions.pdf', file_type: 'pdf', print_name: null },
          ];
          return HttpResponse.json({
            items,
            meta: { total: items.length, current_page: 1, per_page: 50, last_page: 1 },
          });
        }),
      );

      render(<FileManagerPage />);
      await screen.findByText('Benchy');

      const select = screen.getByDisplayValue('All types') as HTMLSelectElement;
      const optionValues = Array.from(select.options).map((o) => o.value);
      expect(optionValues).toContain('pdf');
    });

    it('has sort options', async () => {
      render(<FileManagerPage />);

      await waitFor(() => {
        // Sort dropdown should show Name as default option (persisted to localStorage)
        expect(screen.getByDisplayValue('Name')).toBeInTheDocument();
      });
    });
  });

  describe('selection', () => {
    it('shows select all button', async () => {
      render(<FileManagerPage />);

      await waitFor(() => {
        expect(screen.getByText('Select All')).toBeInTheDocument();
      });
    });

    it('can select files', async () => {
      const user = userEvent.setup();
      render(<FileManagerPage />);

      await waitFor(() => {
        expect(screen.getByText('Benchy')).toBeInTheDocument();
      });

      // Selection is via the card's checkbox only (a plain card click no
      // longer toggles selection). Click Benchy's "Select file" checkbox.
      const card = screen.getByText('Benchy').closest('.group') as HTMLElement;
      await user.click(within(card).getByLabelText('Select file'));

      await waitFor(() => {
        expect(screen.getByText('1 selected')).toBeInTheDocument();
      });
    });

    it('shows bulk actions when files selected', async () => {
      const user = userEvent.setup();
      render(<FileManagerPage />);

      await waitFor(() => {
        expect(screen.getByText('Select All')).toBeInTheDocument();
      });

      await user.click(screen.getByText('Select All'));

      await waitFor(() => {
        expect(screen.getByText('Move')).toBeInTheDocument();
        expect(screen.getByText('Delete')).toBeInTheDocument();
      });
    });
  });

  describe('new folder modal', () => {
    it('opens new folder modal', async () => {
      const user = userEvent.setup();
      render(<FileManagerPage />);

      await waitFor(() => {
        expect(screen.getByText('New Folder')).toBeInTheDocument();
      });

      await user.click(screen.getByText('New Folder'));

      await waitFor(() => {
        expect(screen.getByText('Folder Name')).toBeInTheDocument();
        expect(screen.getByPlaceholderText('e.g., Functional Parts')).toBeInTheDocument();
      });
    });

    it('can create a folder', async () => {
      const user = userEvent.setup();
      render(<FileManagerPage />);

      await waitFor(() => {
        expect(screen.getByText('New Folder')).toBeInTheDocument();
      });

      await user.click(screen.getByText('New Folder'));

      await waitFor(() => {
        expect(screen.getByPlaceholderText('e.g., Functional Parts')).toBeInTheDocument();
      });

      const input = screen.getByPlaceholderText('e.g., Functional Parts');
      await user.type(input, 'My New Folder');

      const createButton = screen.getByRole('button', { name: 'Create' });
      await user.click(createButton);

      // Modal should close after creation
      await waitFor(() => {
        expect(screen.queryByText('Folder Name')).not.toBeInTheDocument();
      });
    });
  });

  describe('empty state', () => {
    it('shows empty state when no files', async () => {
      server.use(
        http.get('/api/v1/library/files', () => {
          return HttpResponse.json({ items: [], meta: { total: 0, current_page: 1, per_page: 50, last_page: 1 } });
        })
      );

      render(<FileManagerPage />);

      await waitFor(() => {
        expect(screen.getByText('No files yet')).toBeInTheDocument();
        expect(screen.getByText('Upload Files')).toBeInTheDocument();
      });
    });
  });

  describe('schedule print', () => {
    it('shows schedule print button when one sliced file is selected', async () => {
      const user = userEvent.setup();
      render(<FileManagerPage />);

      await waitFor(() => {
        expect(screen.getByText('Benchy')).toBeInTheDocument();
      });

      // Select a sliced file (benchy.gcode.3mf) via its checkbox.
      const card = screen.getByText('Benchy').closest('.group') as HTMLElement;
      await user.click(within(card).getByLabelText('Select file'));

      await waitFor(() => {
        expect(screen.getByText(/Schedule/)).toBeInTheDocument();
      });
    });

    it('keeps the schedule print button when several files are selected', async () => {
      // This used to assert the opposite. The dialog takes one file, so a
      // multi-file selection used to have nothing to open — now it opens the
      // same dialog once per file (QueueSequencer), and hiding the button
      // would take away the only way to start that.
      const user = userEvent.setup();
      render(<FileManagerPage />);

      await waitFor(() => {
        expect(screen.getByText('Select All')).toBeInTheDocument();
      });

      await user.click(screen.getByText('Select All'));

      await waitFor(() => {
        expect(screen.getByText(/Schedule/)).toBeInTheDocument();
      });
    });
  });

  describe('STL thumbnail generation', () => {
    it('shows Generate Thumbnails button', async () => {
      render(<FileManagerPage />);

      await waitFor(() => {
        expect(screen.getByText('Generate Thumbnails')).toBeInTheDocument();
      });
    });

    it('Generate Thumbnails button has correct title', async () => {
      render(<FileManagerPage />);

      await waitFor(() => {
        const button = getByHint('Generate thumbnails for STL, OBJ and STEP files missing them');
        expect(button).toBeInTheDocument();
      });
    });

    it('can click Generate Thumbnails button', async () => {
      const user = userEvent.setup();

      server.use(
        http.post('/api/v1/library/generate-stl-thumbnails', () => {
          return HttpResponse.json({
            processed: 1,
            succeeded: 1,
            failed: 0,
            results: [{ file_id: 2, success: true }],
          });
        })
      );

      render(<FileManagerPage />);

      await waitFor(() => {
        expect(screen.getByText('Generate Thumbnails')).toBeInTheDocument();
      });

      const button = screen.getByText('Generate Thumbnails');
      await user.click(button);

      // Button should work without error
      await waitFor(() => {
        expect(screen.getByText('Generate Thumbnails')).toBeInTheDocument();
      });
    });

    it('shows STL file without thumbnail in file list', async () => {
      render(<FileManagerPage />);

      await waitFor(() => {
        // bracket.stl has no thumbnail_path
        expect(screen.getByText('bracket.stl')).toBeInTheDocument();
        expect(screen.getAllByText('STL').length).toBeGreaterThan(0);
      });
    });
  });

  describe('upload modal (FileUploadModal)', () => {
    it('opens upload modal when Upload button is clicked', async () => {
      const user = userEvent.setup();
      render(<FileManagerPage />);

      await waitFor(() => {
        expect(screen.getByText('Upload')).toBeInTheDocument();
      });

      await user.click(screen.getByText('Upload'));

      await waitFor(() => {
        expect(screen.getByText('Upload Files')).toBeInTheDocument();
        expect(screen.getByText(/Drag & drop/)).toBeInTheDocument();
      });
    });

    it('closes upload modal when Cancel is clicked', async () => {
      const user = userEvent.setup();
      render(<FileManagerPage />);

      await waitFor(() => {
        expect(screen.getByText('Upload')).toBeInTheDocument();
      });

      await user.click(screen.getByText('Upload'));

      await waitFor(() => {
        expect(screen.getByText('Upload Files')).toBeInTheDocument();
      });

      await user.click(screen.getByRole('button', { name: 'Cancel' }));

      await waitFor(() => {
        expect(screen.queryByText('Upload Files')).not.toBeInTheDocument();
      });
    });

    it('shows 3MF extraction info when 3MF file is added', async () => {
      const user = userEvent.setup();
      render(<FileManagerPage />);

      await waitFor(() => {
        expect(screen.getByText('Upload')).toBeInTheDocument();
      });

      await user.click(screen.getByText('Upload'));

      await waitFor(() => {
        expect(screen.getByText('Upload Files')).toBeInTheDocument();
      });

      const threemfFile = new File(['content'], 'model.gcode.3mf', { type: 'application/octet-stream' });
      const fileInput = document.querySelector('input[type="file"]') as HTMLInputElement;
      expect(fileInput).toBeInTheDocument();

      await user.upload(fileInput, threemfFile);

      await waitFor(() => {
        expect(screen.getByText('3MF files detected')).toBeInTheDocument();
        expect(screen.getByText(/Printer model.*will be automatically extracted/i)).toBeInTheDocument();
      });
    });

    it('shows STL thumbnail option when STL file is added', async () => {
      const user = userEvent.setup();
      render(<FileManagerPage />);

      await waitFor(() => {
        expect(screen.getByText('Upload')).toBeInTheDocument();
      });

      await user.click(screen.getByText('Upload'));

      await waitFor(() => {
        expect(screen.getByText('Upload Files')).toBeInTheDocument();
      });

      const stlFile = new File(['solid test'], 'model.stl', { type: 'application/sla' });
      const fileInput = document.querySelector('input[type="file"]') as HTMLInputElement;
      expect(fileInput).toBeInTheDocument();

      await user.upload(fileInput, stlFile);

      await waitFor(() => {
        expect(screen.getByText('Thumbnail generation')).toBeInTheDocument(); // STL, OBJ and STEP now
        expect(screen.getByText(/Thumbnails can be generated/i)).toBeInTheDocument();
      });
    });

    it('shows ZIP options when ZIP file is added', async () => {
      const user = userEvent.setup();
      render(<FileManagerPage />);

      await waitFor(() => {
        expect(screen.getByText('Upload')).toBeInTheDocument();
      });

      await user.click(screen.getByText('Upload'));

      await waitFor(() => {
        expect(screen.getByText('Upload Files')).toBeInTheDocument();
      });

      const zipFile = new File(['pk'], 'models.zip', { type: 'application/zip' });
      const fileInput = document.querySelector('input[type="file"]') as HTMLInputElement;
      await user.upload(fileInput, zipFile);

      await waitFor(() => {
        expect(screen.getByText('ZIP files detected')).toBeInTheDocument();
        expect(screen.getByText(/Preserve folder structure/)).toBeInTheDocument();
      });
    });

    it('can add a file via the file input', async () => {
      const user = userEvent.setup();
      render(<FileManagerPage />);

      await waitFor(() => {
        expect(screen.getByText('Upload')).toBeInTheDocument();
      });

      await user.click(screen.getByText('Upload'));

      await waitFor(() => {
        expect(screen.getByText('Upload Files')).toBeInTheDocument();
      });

      const file = new File(['content'], 'model.3mf', { type: 'application/octet-stream' });
      const fileInput = document.querySelector('input[type="file"]') as HTMLInputElement;
      await user.upload(fileInput, file);

      await waitFor(() => {
        expect(screen.getByText('model.3mf')).toBeInTheDocument();
        expect(screen.getByRole('button', { name: /Upload \(1\)/i })).toBeInTheDocument();
      });
    });

    it('uploads file and refreshes file list', async () => {
      server.use(
        http.post('/api/v1/library/files', () => {
          return HttpResponse.json({
            id: 10,
            filename: 'uploaded.3mf',
            file_type: '3mf',
            file_size: 1024,
            thumbnail_path: null,
            duplicate_of: null,
            metadata: null,
          });
        })
      );

      const user = userEvent.setup();
      render(<FileManagerPage />);

      await waitFor(() => {
        expect(screen.getByText('Upload')).toBeInTheDocument();
      });

      await user.click(screen.getByText('Upload'));

      await waitFor(() => {
        expect(screen.getByText('Upload Files')).toBeInTheDocument();
      });

      const file = new File(['content'], 'uploaded.3mf', { type: 'application/octet-stream' });
      const fileInput = document.querySelector('input[type="file"]') as HTMLInputElement;
      await user.upload(fileInput, file);

      const uploadButton = screen.getByRole('button', { name: /Upload \(1\)/i });
      await user.click(uploadButton);

      // Modal should auto-close after upload completes
      await waitFor(() => {
        expect(screen.queryByText('Upload Files')).not.toBeInTheDocument();
      });
    });
  });

  describe('authentication-based UI changes', () => {
    it.skip('hides "Uploaded By" column and user filter when auth is disabled (obsolete – BamDude has always-on auth)', async () => {
      // BamDude's auth is always-on (see CLAUDE.md + AuthContext.authEnabled: true).
      // The "auth disabled" UI mode this test exercised no longer exists in the
      // product. Kept as `.skip` so the intent is preserved in git history for
      // anyone who wonders why the "Uploaded By" column is unconditional now.
      server.use(
        http.get('*/api/v1/auth/status', () => {
          return HttpResponse.json({
            auth_enabled: false,
            requires_setup: false,
          });
        }),
        http.get('/api/v1/library/files', () => {
          const items = [
            {
              id: 1,
              filename: 'test.3mf',
              file_path: '/library/test.3mf',
              file_size: 1048576,
              file_type: '3mf',
              folder_id: null,
              product_ids: [],
              thumbnail_path: null,
              print_name: 'Test File',
              print_time_seconds: 3600,
              duplicate_count: 0,
              created_at: '2024-01-01T00:00:00Z',
              created_by_username: 'testuser',
            },
          ];
          return HttpResponse.json({
            items,
            meta: { total: items.length, current_page: 1, per_page: 50, last_page: 1 },
          });
        })
      );

      render(<FileManagerPage />);

      // Switch to list view to see the column headers
      await waitFor(() => {
        expect(screen.getByText('Test File')).toBeInTheDocument();
      });

      const user = userEvent.setup();
      const listViewButton = screen.getByRole('button', { name: /list/i });
      await user.click(listViewButton);

      // "Uploaded By" column header should not be present
      await waitFor(() => {
        expect(screen.queryByText('Uploaded By')).not.toBeInTheDocument();
      });

      // User filter dropdown should not be present
      expect(screen.queryByLabelText('Filter by user')).not.toBeInTheDocument();
    });

    it('shows "Uploaded By" column and user filter when auth is enabled', async () => {
      // Mock auth enabled
      server.use(
        http.get('*/api/v1/auth/status', () => {
          return HttpResponse.json({
            auth_enabled: true,
            requires_setup: false,
          });
        }),
        http.get('/api/v1/library/files', () => {
          const items = [
            {
              id: 1,
              filename: 'test.3mf',
              file_path: '/library/test.3mf',
              file_size: 1048576,
              file_type: '3mf',
              folder_id: null,
              product_ids: [],
              thumbnail_path: null,
              print_name: 'Test File',
              print_time_seconds: 3600,
              duplicate_count: 0,
              created_at: '2024-01-01T00:00:00Z',
              created_by_username: 'testuser',
            },
          ];
          return HttpResponse.json({
            items,
            meta: { total: items.length, current_page: 1, per_page: 50, last_page: 1 },
          });
        }),
        http.get('/api/v1/users/', () => {
          return HttpResponse.json([
            { id: 1, username: 'testuser' },
            { id: 2, username: 'admin' },
          ]);
        })
      );

      render(<FileManagerPage />);

      // Switch to list view to see the column headers
      await waitFor(() => {
        expect(screen.getByText('Test File')).toBeInTheDocument();
      });

      const user = userEvent.setup();
      const listViewButton = screen.getByRole('button', { name: /list/i });
      await user.click(listViewButton);

      // "Uploaded By" column header should be present
      await waitFor(() => {
        expect(screen.getByText('Uploaded By')).toBeInTheDocument();
      });

      // User filter dropdown should be present
      expect(screen.getByLabelText('Filter by user')).toBeInTheDocument();

      // Username should be displayed in the column
      expect(screen.getByText('testuser')).toBeInTheDocument();
    });
  });

  describe('Internal / External top-level views (#1621)', () => {
    const externalMockFolders = [
      ...mockFolders,
      {
        id: 99,
        name: 'NAS Library',
        parent_id: null,
        file_count: 200,
        is_external: true,
        external_readonly: false,
        external_path: '/mnt/nas',
        children: [],
        products: [],
      },
    ];

    it('shows the External sidebar entry only when at least one external folder is linked', async () => {
      // Default mockFolders have no is_external entries → no External row.
      const { unmount } = render(<FileManagerPage />);
      await waitFor(() => {
        expect(screen.getByText('Internal')).toBeInTheDocument();
      });
      expect(screen.queryByText('External')).not.toBeInTheDocument();
      unmount();

      // With an external folder linked, the row appears.
      server.use(
        http.get('/api/v1/library/folders', () => HttpResponse.json(externalMockFolders)),
      );
      render(<FileManagerPage />);
      await waitFor(() => {
        expect(screen.getByText('External')).toBeInTheDocument();
      });
    });

    it('sends internal_only=true by default ("All Files" = managed storage only)', async () => {
      const scopes: string[] = [];
      server.use(
        http.get('/api/v1/library/folders', () => HttpResponse.json(externalMockFolders)),
        http.get('/api/v1/library/files', ({ request }) => {
          const url = new URL(request.url);
          scopes.push(
            url.searchParams.get('internal_only') === 'true'
              ? 'internal'
              : url.searchParams.get('external_only') === 'true'
                ? 'external'
                : 'all',
          );
          return HttpResponse.json({
            items: mockFiles,
            meta: { total: mockFiles.length, current_page: 1, per_page: 50, last_page: 1 },
          });
        }),
      );

      render(<FileManagerPage />);
      await waitFor(() => {
        expect(scopes).toContain('internal');
      });
    });

    it('switches to external_only=true when the External sidebar entry is clicked', async () => {
      const scopes: string[] = [];
      server.use(
        http.get('/api/v1/library/folders', () => HttpResponse.json(externalMockFolders)),
        http.get('/api/v1/library/files', ({ request }) => {
          const url = new URL(request.url);
          scopes.push(
            url.searchParams.get('internal_only') === 'true'
              ? 'internal'
              : url.searchParams.get('external_only') === 'true'
                ? 'external'
                : 'all',
          );
          return HttpResponse.json({ items: [], meta: { total: 0, current_page: 1, per_page: 50, last_page: 1 } });
        }),
      );

      const { default: userEvent } = await import('@testing-library/user-event');
      const user = userEvent.setup();
      render(<FileManagerPage />);
      await waitFor(() => expect(screen.getByText('External')).toBeInTheDocument());

      await user.click(screen.getByText('External'));

      await waitFor(() => {
        expect(scopes).toContain('external');
      });
    });
  });

  // ⚠️ The slice entry used to be gated on the sidecar being enabled, so with
  // it off there was no slicer entry at all — not even the desktop hand-off,
  // which has always worked and simply had no way in from this menu.
  describe('the slice entry falls back to the desktop slicer', () => {
    beforeEach(() => {
      vi.mocked(openInSlicer).mockClear();
      server.use(
        http.post('/api/v1/library/files/:id/slicer-token', () => HttpResponse.json({ token: 'test-token' })),
      );
    });

    it('hands the file to the desktop slicer when the sidecar is off', async () => {
      // OrcaSlicer takes an STL over its link; Bambu Studio would not.
      server.use(http.get('/api/v1/settings/ui-preferences', () => HttpResponse.json({ preferred_slicer: 'orcaslicer' })));
      const user = userEvent.setup();
      render(<FileManagerPage />);

      await waitFor(() => expect(screen.getByText('bracket.stl')).toBeInTheDocument());
      // The overflow menu is the last button on the card, and it portals its
      // contents out of the card — hence the document-level query below.
      const card = screen.getByText('bracket.stl').closest('.group') as HTMLElement;
      await user.click(within(card).getByRole('button', { name: 'File actions' }));
      await user.click(await screen.findByText('Open in Slicer'));

      await waitFor(() => {
        // The STL keeps its own extension on the way to the slicer (upstream #3849).
        expect(openInSlicer).toHaveBeenCalledWith(
          expect.stringMatching(/\/library\/files\/2\/dl\/test-token\/bracket\.stl$/),
          'orcaslicer',
        );
      });
    });

    it('offers no handoff Bambu Studio would refuse (upstream e2493132)', async () => {
      // Bambu Studio refuses anything but a 3MF over its link, before fetching.
      const user = userEvent.setup();
      render(<FileManagerPage />);

      await waitFor(() => expect(screen.getByText('bracket.stl')).toBeInTheDocument());
      const card = screen.getByText('bracket.stl').closest('.group') as HTMLElement;
      await user.click(within(card).getByRole('button', { name: 'File actions' }));

      await screen.findByText('Download');
      expect(screen.queryByText('Open in Slicer')).not.toBeInTheDocument();
    });

    it('offers the server slice when the sidecar is on', async () => {
      server.use(http.get('/api/v1/settings/ui-preferences', () => HttpResponse.json({ use_slicer_api: true })));
      const user = userEvent.setup();
      render(<FileManagerPage />);

      await waitFor(() => expect(screen.getByText('bracket.stl')).toBeInTheDocument());
      const card = screen.getByText('bracket.stl').closest('.group') as HTMLElement;
      await user.click(within(card).getByRole('button', { name: 'File actions' }));

      // The label is the tell: the same entry, a different action behind it.
      expect(await screen.findByText('Slice')).toBeInTheDocument();
      expect(screen.queryByText('Open in Slicer')).not.toBeInTheDocument();
    });
  });
});
