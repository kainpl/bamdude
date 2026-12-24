/**
 * A browser that cannot create a WebGL context (upstream #3998).
 *
 * three.js throws from the WebGLRenderer constructor when no WebGL2 context
 * can be had (hardware acceleration off, too many live contexts). The throw
 * came out of a mount effect, so the whole page crashed instead of the
 * preview saying what was wrong. All three viewers – the classic G-code one
 * makes its renderer inside gcode-preview – catch it and say so in their own area.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen } from '@testing-library/react';

const mocks = vi.hoisted(() => ({ controls: vi.fn(), previews: vi.fn(), fail: true }));

vi.mock('three', async (importOriginal) => {
  const actual = await importOriginal<typeof import('three')>();
  class FailingWebGLRenderer {
    domElement = document.createElement('canvas');
    constructor() {
      if (mocks.fail) throw new Error('Error creating WebGL context.');
    }
    setSize() {}
    setPixelRatio() {}
    render() {}
    dispose() {}
    forceContextLoss() {}
  }
  return { ...actual, WebGLRenderer: FailingWebGLRenderer };
});

vi.mock('three/examples/jsm/controls/OrbitControls.js', () => ({
  OrbitControls: class {
    constructor() {
      mocks.controls();
    }
    update() {}
    dispose() {}
  },
}));

vi.mock('gcode-preview', () => ({
  WebGLPreview: class {
    constructor() {
      mocks.previews();
      throw new Error('Error creating WebGL context.');
    }
  },
}));

import { ModelViewer } from '../../components/ModelViewer';
import { GcodeToolpathViewer } from '../../components/GcodeToolpathViewer';
import { GcodeViewer } from '../../components/GcodeViewer';

const MESSAGE = /The 3D preview needs WebGL/;

describe('viewers without WebGL (upstream #3998)', () => {
  beforeEach(() => {
    mocks.fail = true;
    mocks.controls.mockClear();
    mocks.previews.mockClear();
    vi.spyOn(console, 'error').mockImplementation(() => {});
    // Held pending: the message must not depend on the file.
    vi.stubGlobal('fetch', vi.fn(() => new Promise(() => {})));
    vi.stubGlobal(
      'ResizeObserver',
      class {
        observe() {}
        unobserve() {}
        disconnect() {}
      },
    );
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('the model viewer says so instead of taking the page down', async () => {
    render(<ModelViewer url="/api/v1/library/files/1/download" fileType="3mf" />);
    expect(await screen.findByRole('alert')).toHaveTextContent(MESSAGE);
    // Setup stopped at the renderer: no controls, no spinner left behind.
    expect(mocks.controls).not.toHaveBeenCalled();
    expect(document.querySelector('.animate-spin')).toBeNull();
  });

  it('the model viewer tries again for another file', async () => {
    const { rerender } = render(<ModelViewer url="/api/v1/library/files/1/download" fileType="3mf" />);
    expect(await screen.findByRole('alert')).toBeInTheDocument();
    mocks.fail = false;
    rerender(<ModelViewer url="/api/v1/library/files/2/download" fileType="3mf" />);
    expect(screen.queryByRole('alert')).toBeNull();
    expect(mocks.controls).toHaveBeenCalledTimes(1);
  });

  it('the toolpath viewer says so instead of taking the page down', async () => {
    render(<GcodeToolpathViewer gcodeUrl="/api/v1/archives/1/gcode" />);
    expect(await screen.findByRole('alert')).toHaveTextContent(MESSAGE);
    expect(mocks.controls).not.toHaveBeenCalled();
    expect(document.querySelector('.animate-spin')).toBeNull();
  });

  it('the classic G-code viewer says so instead of taking the page down', async () => {
    render(<GcodeViewer gcodeUrl="/api/v1/archives/1/gcode" />);
    expect(await screen.findByRole('alert')).toHaveTextContent(MESSAGE);
    expect(mocks.previews).toHaveBeenCalled();
    expect(document.querySelector('.animate-spin')).toBeNull();
    // Nothing to draw into, so the G-code is not downloaded.
    expect(fetch).not.toHaveBeenCalled();
  });
});
