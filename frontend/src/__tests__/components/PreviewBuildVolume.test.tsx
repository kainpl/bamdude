/**
 * The previews draw the bed the file was prepared for (upstream #3813).
 *
 * A printer file fell back to a 256 x 256 mm bed, so a 300 mm part sliced for
 * an H2D hung off the grid. Its viewer now passes the build volume the plates
 * answer reports to both tabs, and keeps the default when the file does not say.
 * A library file and an archive take theirs from the capabilities answer, as
 * before.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, screen } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { render, getByHint } from '../utils';
import { server } from '../mocks/server';
import { FileManagerModal } from '../../components/FileManagerModal';
import { ModelViewerModal } from '../../components/ModelViewerModal';

type Volume = { x: number; y: number; z: number } | undefined;
const volumeText = (v: Volume) => (v ? `${v.x}x${v.y}x${v.z}` : 'default');

vi.mock('../../components/ModelViewer', () => ({
  ModelViewer: ({ buildVolume }: { buildVolume?: Volume }) => (
    <div data-testid="model-viewer" data-volume={volumeText(buildVolume)} />
  ),
}));
vi.mock('../../components/GcodePreview', () => ({
  GcodePreview: ({ buildVolume }: { buildVolume?: Volume }) => (
    <div data-testid="gcode-preview" data-volume={volumeText(buildVolume)} />
  ),
}));

const H2D = { x: 350, y: 320, z: 325 };

const printerFile = (build_volume: Volume | null) => [
  http.get('/api/v1/printers/:id/files', () =>
    HttpResponse.json({
      files: [{ name: 'h2d.gcode.3mf', path: '/cache/h2d.gcode.3mf', size: 10, is_directory: false, mtime: null }],
    }),
  ),
  http.get('/api/v1/printers/:id/storage', () => HttpResponse.json({ used_bytes: 1, free_bytes: 1 })),
  http.get('/api/v1/printers/:id/files/plates', () =>
    HttpResponse.json({
      printer_id: 1,
      path: '/cache/h2d.gcode.3mf',
      filename: 'h2d.gcode.3mf',
      archive_id: null,
      plates: [],
      is_multi_plate: false,
      build_volume,
    }),
  ),
];

async function openThePrinterFile() {
  render(<FileManagerModal printerId={1} printerName="H2D" onClose={vi.fn()} />);
  const name = await screen.findByText('h2d.gcode.3mf');
  fireEvent.click(getByHint('3D View', name.closest('div') as HTMLElement));
}

describe('preview bed size (upstream #3813)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('draws a printer file on its bed in both tabs', async () => {
    server.use(...printerFile(H2D));
    await openThePrinterFile();

    const viewer = await screen.findByTestId('model-viewer');
    await vi.waitFor(() => expect(viewer.getAttribute('data-volume')).toBe('350x320x325'));
    fireEvent.click(screen.getByRole('button', { name: /G-code/i }));
    expect((await screen.findByTestId('gcode-preview')).getAttribute('data-volume')).toBe('350x320x325');
  });

  it('keeps the default bed for a printer file that does not say', async () => {
    server.use(...printerFile(null));
    await openThePrinterFile();

    const viewer = await screen.findByTestId('model-viewer');
    expect(viewer.getAttribute('data-volume')).toBe('default');
  });

  it('draws a library file on the bed its capabilities report', async () => {
    server.use(
      http.get('/api/v1/library/files/:id/capabilities', () =>
        HttpResponse.json({ has_model: true, has_gcode: false, build_volume: H2D, filament_colors: [] }),
      ),
      http.get('/api/v1/library/files/:id/plates', () =>
        HttpResponse.json({ file_id: 7, filename: 'h2d.3mf', is_multi_plate: false, plates: [], build_volume: H2D }),
      ),
    );
    render(<ModelViewerModal libraryFileId={7} title="h2d" fileType="3mf" onClose={vi.fn()} />);

    const viewer = await screen.findByTestId('model-viewer');
    expect(viewer.getAttribute('data-volume')).toBe('350x320x325');
  });
});
