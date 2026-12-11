/**
 * Tests for the ModelViewerModal component.
 * Tests fullscreen toggle, plate selector, object counts, and tab switching.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, screen, fireEvent, waitFor } from '@testing-library/react';
import { render, findByHint } from '../utils';
import { ModelViewerModal } from '../../components/ModelViewerModal';
import { http, HttpResponse } from 'msw';
import { server } from '../mocks/server';
import i18n from '../../i18n';
import { openInSlicer } from '../../utils/slicer';

vi.mock('../../utils/slicer', async () => {
  const actual = await vi.importActual<Record<string, unknown>>('../../utils/slicer');
  return { ...actual, openInSlicer: vi.fn() };
});

// Mock ModelViewer and GcodeViewer to avoid WebGL/Three.js issues in tests
const viewerUrls = vi.hoisted(() => [] as string[]);
vi.mock('../../components/ModelViewer', () => ({
  ModelViewer: ({ className, url }: { className?: string; url: string }) => {
    viewerUrls.push(url);
    return (
      <div data-testid="model-viewer" className={className}>
        Model Viewer Mock
      </div>
    );
  },
}));

vi.mock('../../components/GcodeViewer', () => ({
  GcodeViewer: ({ className }: { className?: string }) => (
    <div data-testid="gcode-viewer" className={className}>
      G-code Viewer Mock
    </div>
  ),
}));

const mockCapabilities = {
  has_model: true,
  has_gcode: true,
  has_source: false,
  build_volume: { x: 256, y: 256, z: 256 },
  filament_colors: ['#00ae42'],
};

const mockPlatesResponse = {
  is_multi_plate: true,
  plates: [
    {
      index: 1,
      name: 'Plate 1',
      has_thumbnail: true,
      thumbnail_url: '/api/v1/archives/1/plates/1/thumbnail',
      print_time_seconds: 3600,
      filament_used_grams: 50.5,
      object_count: 3,
      objects: ['Cube', 'Sphere', 'Cylinder'],
      filaments: [{ color: '#00ae42', type: 'PLA', name: 'Bambu PLA Basic' }],
    },
    {
      index: 2,
      name: 'Plate 2',
      has_thumbnail: true,
      thumbnail_url: '/api/v1/archives/1/plates/2/thumbnail',
      print_time_seconds: 1800,
      filament_used_grams: 25.0,
      object_count: 2,
      objects: ['Base', 'Cover'],
      filaments: [{ color: '#ff0000', type: 'PLA', name: 'Red PLA' }],
    },
  ],
};

const mockSinglePlateResponse = {
  is_multi_plate: false,
  plates: [
    {
      index: 1,
      name: null,
      has_thumbnail: false,
      thumbnail_url: null,
      print_time_seconds: 7200,
      filament_used_grams: 100.0,
      object_count: 5,
      objects: ['Model 1', 'Model 2', 'Model 3', 'Model 4', 'Model 5'],
      filaments: [],
    },
  ],
};

describe('ModelViewerModal', () => {
  const mockOnClose = vi.fn();

  beforeEach(() => {
    vi.clearAllMocks();
    server.use(
      http.get('/api/v1/archives/:id/capabilities', () => {
        return HttpResponse.json(mockCapabilities);
      }),
      http.get('/api/v1/archives/:id/plates', () => {
        return HttpResponse.json(mockPlatesResponse);
      })
    );
  });

  describe('rendering', () => {
    it('renders the modal with title', async () => {
      render(
        <ModelViewerModal
          archiveId={1}
          title="Test Model.3mf"
          onClose={mockOnClose}
        />
      );

      expect(screen.getByText('Test Model.3mf')).toBeInTheDocument();
    });

    it('renders Open in Slicer button', async () => {
      render(
        <ModelViewerModal
          archiveId={1}
          title="Test Model"
          onClose={mockOnClose}
        />
      );

      await waitFor(() => {
        expect(screen.getByText('Open in Slicer')).toBeInTheDocument();
      });
    });

    it('shows loading spinner while fetching capabilities', () => {
      server.use(
        http.get('/api/v1/archives/:id/capabilities', async () => {
          await new Promise((r) => setTimeout(r, 100));
          return HttpResponse.json(mockCapabilities);
        })
      );

      render(
        <ModelViewerModal
          archiveId={1}
          title="Test Model"
          onClose={mockOnClose}
        />
      );

      const loader = document.querySelector('.animate-spin');
      expect(loader).toBeInTheDocument();
    });
  });

  describe('tabs', () => {
    it('renders 3D Model and G-code tabs', async () => {
      render(
        <ModelViewerModal
          archiveId={1}
          title="Test Model"
          onClose={mockOnClose}
        />
      );

      await waitFor(() => {
        expect(screen.getByText('3D Model')).toBeInTheDocument();
        expect(screen.getByText('G-code Preview')).toBeInTheDocument();
      });
    });

    it('hides 3D Model tab when has_model is false', async () => {
      // Per the 0.4.2b3 capability rework, unavailable tabs are no longer
      // rendered with a "(not available)" suffix — the tab bar collapses to
      // whichever capabilities exist for that source. has_gcode stays true
      // so we have at least one tab to render (the bar itself only renders
      // when there's something to show).
      server.use(
        http.get('/api/v1/archives/:id/capabilities', () => {
          return HttpResponse.json({
            ...mockCapabilities,
            has_model: false,
          });
        })
      );

      render(
        <ModelViewerModal
          archiveId={1}
          title="Test Model"
          onClose={mockOnClose}
        />
      );

      await waitFor(() => {
        expect(screen.getByText('G-code Preview')).toBeInTheDocument();
      });
      expect(screen.queryByText('3D Model')).not.toBeInTheDocument();
    });

    it('hides G-code tab when has_gcode is false', async () => {
      server.use(
        http.get('/api/v1/archives/:id/capabilities', () => {
          return HttpResponse.json({
            ...mockCapabilities,
            has_gcode: false,
          });
        })
      );

      render(
        <ModelViewerModal
          archiveId={1}
          title="Test Model"
          onClose={mockOnClose}
        />
      );

      await waitFor(() => {
        expect(screen.getByText('3D Model')).toBeInTheDocument();
      });
      expect(screen.queryByText('G-code Preview')).not.toBeInTheDocument();
    });
  });

  describe('fullscreen', () => {
    it('renders fullscreen toggle button', async () => {
      render(
        <ModelViewerModal
          archiveId={1}
          title="Test Model"
          onClose={mockOnClose}
        />
      );

      await waitFor(() => {
        // Look for the maximize icon button
        const buttons = screen.getAllByRole('button');
        const fullscreenButton = buttons.find(
          (btn) => btn.querySelector('.lucide-maximize-2') || btn.dataset.hint === 'Enter fullscreen'
        );
        expect(fullscreenButton).toBeInTheDocument();
      });
    });
  });

  describe('the fill-the-window toggle', () => {
    it('is named in the interface language, both ways', async () => {
      await i18n.changeLanguage('uk');
      try {
        render(<ModelViewerModal archiveId={1} title="Test Model" onClose={mockOnClose} />);

        fireEvent.click(await findByHint('На все вікно'));
        expect(await findByHint('Звичайний розмір')).toBeInTheDocument();
      } finally {
        await i18n.changeLanguage('en');
      }
    });
  });

  describe('object count', () => {
    it('displays object count for multi-plate files', async () => {
      render(
        <ModelViewerModal
          archiveId={1}
          title="Test Model"
          onClose={mockOnClose}
        />
      );

      await waitFor(() => {
        // Total objects across both plates = 3 + 2 = 5
        // The header shows "All Plates: 5 objects" in a span
        const objectCountBadge = screen.getByText(/All Plates.*5 objects/);
        expect(objectCountBadge).toBeInTheDocument();
      });
    });

    it('updates object count when plate is selected', async () => {
      render(
        <ModelViewerModal
          archiveId={1}
          title="Test Model"
          onClose={mockOnClose}
        />
      );

      await waitFor(() => {
        expect(screen.getByText('Plate 1')).toBeInTheDocument();
      });

      // Click on Plate 1
      fireEvent.click(screen.getByText('Plate 1'));

      await waitFor(() => {
        // Plate 1 has 3 objects - header should update to show "Plate 1: 3 objects"
        const objectCountBadge = screen.getByText(/Plate 1.*3 objects/);
        expect(objectCountBadge).toBeInTheDocument();
      });
    });
  });

  describe('plate selector', () => {
    it('shows plates panel for multi-plate files', async () => {
      render(
        <ModelViewerModal
          archiveId={1}
          title="Test Model"
          onClose={mockOnClose}
        />
      );

      await waitFor(() => {
        expect(screen.getByText('Plates')).toBeInTheDocument();
        // Use getAllByText for "All Plates" since it appears in header and panel
        const allPlatesElements = screen.getAllByText('All Plates');
        expect(allPlatesElements.length).toBeGreaterThan(0);
        expect(screen.getByText('2 plates')).toBeInTheDocument();
      });
    });

    it('shows individual plate buttons', async () => {
      render(
        <ModelViewerModal
          archiveId={1}
          title="Test Model"
          onClose={mockOnClose}
        />
      );

      await waitFor(() => {
        expect(screen.getByText('Plate 1')).toBeInTheDocument();
        expect(screen.getByText('Plate 2')).toBeInTheDocument();
      });
    });

    it('shows object count for each plate', async () => {
      render(
        <ModelViewerModal
          archiveId={1}
          title="Test Model"
          onClose={mockOnClose}
        />
      );

      await waitFor(() => {
        // Each plate shows its object count in the grid
        expect(screen.getByText('3 objects')).toBeInTheDocument();
        expect(screen.getByText('2 objects')).toBeInTheDocument();
      });
    });

    it('hides plates panel for single-plate files', async () => {
      server.use(
        http.get('/api/v1/archives/:id/plates', () => {
          return HttpResponse.json(mockSinglePlateResponse);
        })
      );

      render(
        <ModelViewerModal
          archiveId={1}
          title="Test Model"
          onClose={mockOnClose}
        />
      );

      await waitFor(() => {
        // Should show object count but not plate selector
        expect(screen.getByText(/5 objects/)).toBeInTheDocument();
      });

      // Plates panel should not be shown for single plate
      expect(screen.queryByText('2 plates')).not.toBeInTheDocument();
    });

    it('selects All Plates by default', async () => {
      render(
        <ModelViewerModal
          archiveId={1}
          title="Test Model"
          onClose={mockOnClose}
        />
      );

      await waitFor(() => {
        // Find the All Plates button in the grid (the one with "2 plates" sibling text)
        const platesCountText = screen.getByText('2 plates');
        const allPlatesButton = platesCountText.closest('button');
        // The selected button should have the green border class
        expect(allPlatesButton).toHaveClass('border-bambu-green');
      });
    });

    it('allows plate selection via click', async () => {
      render(
        <ModelViewerModal
          archiveId={1}
          title="Test Model"
          onClose={mockOnClose}
        />
      );

      await waitFor(() => {
        expect(screen.getByText('Plate 1')).toBeInTheDocument();
      });

      // Click on Plate 1 - this should not throw
      const plate1Button = screen.getByText('Plate 1').closest('button');
      expect(plate1Button).toBeInTheDocument();
      fireEvent.click(plate1Button!);

      // After clicking, the header should show Plate 1 info
      await waitFor(() => {
        expect(screen.getByText(/Plate 1.*3 objects/)).toBeInTheDocument();
      });
    });
  });

  describe('close behavior', () => {
    it('calls onClose when X button is clicked', async () => {
      render(
        <ModelViewerModal
          archiveId={1}
          title="Test Model"
          onClose={mockOnClose}
        />
      );

      const closeButton = screen.getAllByRole('button').find(
        (btn) => btn.querySelector('.lucide-x')
      );

      if (closeButton) {
        fireEvent.click(closeButton);
        expect(mockOnClose).toHaveBeenCalled();
      }
    });

    it('calls onClose when Escape key is pressed', () => {
      render(
        <ModelViewerModal
          archiveId={1}
          title="Test Model"
          onClose={mockOnClose}
        />
      );

      fireEvent.keyDown(window, { key: 'Escape' });
      expect(mockOnClose).toHaveBeenCalled();
    });

    it('does NOT close when the backdrop is clicked', () => {
      render(
        <ModelViewerModal
          archiveId={1}
          title="Test Model"
          onClose={mockOnClose}
        />
      );

      const backdrop = screen.getByRole('dialog').parentElement as HTMLElement;
      fireEvent.click(backdrop);
      expect(mockOnClose).not.toHaveBeenCalled();
    });
  });

  describe('library file mode', () => {
    it('renders for library file', async () => {
      server.use(
        http.get('/api/v1/library/files/:id/plates', () => {
          return HttpResponse.json(mockSinglePlateResponse);
        })
      );

      render(
        <ModelViewerModal
          libraryFileId={1}
          title="Library Model.3mf"
          fileType="3mf"
          onClose={mockOnClose}
        />
      );

      expect(screen.getByText('Library Model.3mf')).toBeInTheDocument();

      await waitFor(() => {
        expect(screen.getByText('3D Model')).toBeInTheDocument();
      });
    });

    it('disables Open in Slicer for a file no desktop slicer takes over a link', async () => {
      render(
        <ModelViewerModal
          libraryFileId={1}
          title="Model.obj"
          fileType="obj"
          onClose={mockOnClose}
        />
      );

      await waitFor(() => {
        const slicerButton = screen.getByText('Open in Slicer').closest('button');
        expect(slicerButton).toBeDisabled();
      });
    });

    it('promotes OrcaSlicer for an STL when Bambu Studio is preferred (upstream e2493132)', async () => {
      server.use(
        http.post('/api/v1/library/files/:id/slicer-token', () => HttpResponse.json({ token: 'tok' })),
      );
      // Bambu Studio refuses anything but .3mf over its link handler; OrcaSlicer
      // does not. The file can open — just not in the preferred slicer.
      render(
        <ModelViewerModal
          libraryFileId={1}
          title="Model.stl"
          fileType="stl"
          onClose={mockOnClose}
        />
      );

      const primary = await screen.findByRole('button', { name: 'Open in OrcaSlicer' });
      expect(primary).toBeEnabled();
      expect(screen.queryByRole('button', { name: 'More slicer options' })).not.toBeInTheDocument();
      fireEvent.click(primary);
      await waitFor(() => expect(openInSlicer).toHaveBeenCalledWith(expect.any(String), 'orcaslicer'));
      // The slicer picks its loader from the URL's name: an STL must not be
      // handed over as Model.stl.3mf (upstream #3849).
      expect(vi.mocked(openInSlicer).mock.calls[0][0]).toMatch(/\/dl\/tok\/Model\.stl$/);
    });

    it('hands an STL whose display name has no extension over as .stl (upstream #3849)', async () => {
      server.use(
        http.post('/api/v1/library/files/:id/slicer-token', () => HttpResponse.json({ token: 'tok' })),
      );
      render(
        <ModelViewerModal
          libraryFileId={1}
          title="Bracket v2"
          fileType="stl"
          onClose={mockOnClose}
        />
      );

      fireEvent.click(await screen.findByRole('button', { name: 'Open in OrcaSlicer' }));
      await waitFor(() => expect(openInSlicer).toHaveBeenCalled());
      expect(vi.mocked(openInSlicer).mock.calls[0][0]).toMatch(/\/dl\/tok\/Bracket%20v2\.stl$/);
    });

    it('shows a STEP file through its view mesh, never the original', async () => {
      viewerUrls.length = 0;
      server.use(
        http.get('/api/v1/library/files/:id/capabilities', () =>
          HttpResponse.json({ ...mockCapabilities, has_gcode: false, view_mesh: 'ready' }),
        ),
      );
      render(<ModelViewerModal libraryFileId={5} title="Part.STEP" fileType="step" onClose={mockOnClose} />);
      expect(await screen.findByTestId('model-viewer')).toBeInTheDocument();
      expect(viewerUrls.length).toBeGreaterThan(0);
      for (const url of viewerUrls) expect(url).toBe('/api/v1/library/files/5/view-mesh');
    });

    it('a late probe answer of the previous file never reaches the next one', async () => {
      let releaseFirst!: () => void;
      const first = new Promise<void>((resolve) => {
        releaseFirst = resolve;
      });
      server.use(
        http.get('/api/v1/library/files/:id/capabilities', async ({ params }) => {
          if (params.id === '5') {
            await first;
            return HttpResponse.json({ ...mockCapabilities, has_gcode: false, view_mesh: 'missing' });
          }
          return HttpResponse.json({ ...mockCapabilities, has_gcode: false, view_mesh: 'ready' });
        }),
      );
      const { rerender } = render(
        <ModelViewerModal libraryFileId={5} title="a.step" fileType="step" onClose={mockOnClose} />,
      );
      rerender(<ModelViewerModal libraryFileId={6} title="b.step" fileType="step" onClose={mockOnClose} />);
      expect(await screen.findByTestId('model-viewer')).toBeInTheDocument();
      await act(async () => {
        releaseFirst();
        await new Promise((resolve) => setTimeout(resolve, 50));
      });
      expect(screen.getByTestId('model-viewer')).toBeInTheDocument();
      expect(screen.queryByText(i18n.t('modelViewer.stepMesh.missing'))).not.toBeInTheDocument();
    });

    it('a failed probe of a STEP file is explained, never rendered from the original', async () => {
      viewerUrls.length = 0;
      server.use(
        http.get('/api/v1/library/files/:id/capabilities', () => HttpResponse.json({ detail: 'boom' }, { status: 500 })),
      );
      render(<ModelViewerModal libraryFileId={5} title="part.stp" fileType="stp" onClose={mockOnClose} />);
      expect(await screen.findByText(i18n.t('modelViewer.stepMesh.probeFailed'))).toBeInTheDocument();
      expect(screen.queryByTestId('model-viewer')).not.toBeInTheDocument();
      expect(viewerUrls).toEqual([]);
    });
  });

  describe('slicer split button', () => {
    it('shows both slicers in the dropdown when BamDude is the default slicer', async () => {
      server.use(
        http.get('/api/v1/settings/ui-preferences', () => {
          return HttpResponse.json({ use_slicer_api: true });
        }),
        http.get('/api/v1/library/files/:id/plates', () => {
          return HttpResponse.json(mockSinglePlateResponse);
        })
      );

      render(
        <ModelViewerModal
          libraryFileId={1}
          title="Model.3mf"
          fileType="3mf"
          onClose={mockOnClose}
          onSliceWithBamDude={vi.fn()}
        />
      );

      await waitFor(() => {
        expect(screen.getByRole('button', { name: 'Slice' })).toBeInTheDocument();
      });

      fireEvent.click(screen.getByRole('button', { name: 'More slicer options' }));

      await waitFor(() => {
        expect(screen.getByText('Open in Bambu Studio')).toBeInTheDocument();
        expect(screen.getByText('Open in OrcaSlicer')).toBeInTheDocument();
      });
    });

    it('opens the selected local slicer from the BamDude dropdown', async () => {
      server.use(
        http.get('/api/v1/settings/ui-preferences', () => {
          return HttpResponse.json({ use_slicer_api: true });
        }),
        http.get('/api/v1/library/files/:id/plates', () => {
          return HttpResponse.json(mockSinglePlateResponse);
        })
      );

      render(
        <ModelViewerModal
          libraryFileId={1}
          title="Model.3mf"
          fileType="3mf"
          onClose={mockOnClose}
          onSliceWithBamDude={vi.fn()}
        />
      );

      await waitFor(() => {
        expect(screen.getByRole('button', { name: 'Slice' })).toBeInTheDocument();
      });

      fireEvent.click(screen.getByRole('button', { name: 'More slicer options' }));

      const orcaItem = await screen.findByText('Open in OrcaSlicer');
      fireEvent.click(orcaItem);

      await waitFor(() => {
        expect(openInSlicer).toHaveBeenCalledWith(expect.any(String), 'orcaslicer');
      });
    });

    it('shows only the non-preferred slicer in the dropdown for a desktop handoff', async () => {
      render(
        <ModelViewerModal
          archiveId={1}
          title="Test Model"
          onClose={mockOnClose}
        />
      );

      await waitFor(() => {
        expect(screen.getByRole('button', { name: 'Open in Slicer' })).toBeInTheDocument();
      });

      fireEvent.click(screen.getByRole('button', { name: 'More slicer options' }));

      await waitFor(() => {
        expect(screen.getByText('Open in OrcaSlicer')).toBeInTheDocument();
      });
      expect(screen.queryByText('Open in Bambu Studio')).not.toBeInTheDocument();
    });

    it('offers Bambu Studio when the preferred desktop slicer is OrcaSlicer', async () => {
      server.use(
        http.get('/api/v1/settings/ui-preferences', () => {
          return HttpResponse.json({ preferred_slicer: 'orcaslicer' });
        })
      );

      render(
        <ModelViewerModal
          archiveId={1}
          title="Test Model"
          onClose={mockOnClose}
        />
      );

      await waitFor(() => {
        expect(screen.getByRole('button', { name: 'Open in Slicer' })).toBeInTheDocument();
      });

      fireEvent.click(screen.getByRole('button', { name: 'More slicer options' }));

      await waitFor(() => {
        expect(screen.getByText('Open in Bambu Studio')).toBeInTheDocument();
      });
      expect(screen.queryByText('Open in OrcaSlicer')).not.toBeInTheDocument();
    });

    it('does not render a split chevron when the file cannot open in a slicer', async () => {
      render(
        <ModelViewerModal
          libraryFileId={1}
          title="Model.obj"
          fileType="obj"
          onClose={mockOnClose}
        />
      );

      await waitFor(() => {
        expect(screen.getByRole('button', { name: 'Open in Slicer' })).toBeDisabled();
      });

      expect(screen.queryByRole('button', { name: 'More slicer options' })).not.toBeInTheDocument();
    });

    it('offers only OrcaSlicer beside the server slice for an STL', async () => {
      // Bambu Studio would refuse the STL over its link (upstream e2493132).
      server.use(
        http.get('/api/v1/settings/ui-preferences', () => {
          return HttpResponse.json({ use_slicer_api: true });
        })
      );

      render(
        <ModelViewerModal
          libraryFileId={1}
          title="Model.stl"
          fileType="stl"
          onClose={mockOnClose}
          onSliceWithBamDude={vi.fn()}
        />
      );

      await waitFor(() => {
        expect(screen.getByRole('button', { name: 'Slice' })).toBeInTheDocument();
      });

      fireEvent.click(screen.getByRole('button', { name: 'More slicer options' }));
      expect(await screen.findByText('Open in OrcaSlicer')).toBeInTheDocument();
      expect(screen.queryByText('Open in Bambu Studio')).not.toBeInTheDocument();
    });
  });
});
