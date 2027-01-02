/** Settings → Slicing: each slicer is the one installed on BamDude's computer or a sidecar at an address. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { render } from '../utils';
import { api, type AppSettings, type InstalledSlicer, type SlicerHealth, type SlicerSource } from '../../api/client';
import { SlicerSourceCard } from '../../components/SlicerSourceCard';
import { SettingsDraftContext, type SettingsDraft } from '../../pages/settings/settingsDraftContext';
import * as auth from '../../contexts/AuthContext';
import i18n from '../../i18n';
import { useState } from 'react';

const found: InstalledSlicer = {
  state: 'available', reason: null, version: '02.09.02.65', checked_version: '02.09.02.65', downloaded_bytes: null,
  restarts: 0, sidecar_version: null, sidecar_node_version: null, sidecar_commit: null, path: 'C:\\Program Files\\Bambu Studio',
};

let saved: { source: SlicerSource; installed: InstalledSlicer };
let health: SlicerHealth;

function Page({ start, onChange }: { start: SlicerSource; onChange: (key: string, value: unknown) => void }) {
  const [settings, setSettings] = useState({ slicer_source_bambu_studio: start, bambu_studio_api_url: 'http://nas:3001' } as AppSettings);
  const updateSetting = ((key: string, value: unknown) => {
    onChange(key, value);
    setSettings((old) => ({ ...old, [key]: value }));
  }) as SettingsDraft['updateSetting'];
  return (
    <SettingsDraftContext.Provider value={{ localSettings: settings, updateSetting } as SettingsDraft}>
      <SlicerSourceCard kind="bambu_studio" />
    </SettingsDraftContext.Provider>
  );
}

function show(start: SlicerSource = saved.source) {
  const onChange = vi.fn();
  render(<Page start={start} onChange={onChange} />);
  return onChange;
}

const here = () => screen.getByRole('radio', { name: /Installed on this computer/ });
const sidecar = () => screen.getByRole('radio', { name: /Sidecar at an address/ });

beforeEach(() => {
  saved = { source: 'sidecar', installed: found };
  health = { healthy: true, source: 'sidecar', url: 'http://nas:3001', version: '02.09.02.65' };
  vi.spyOn(api, 'getSlicerSources').mockImplementation(async () => ({ bambu_studio: saved, orcaslicer: saved }));
  vi.spyOn(api, 'getSlicerHealth').mockImplementation(async () => health);
});

afterEach(() => vi.restoreAllMocks());

describe('SlicerSourceCard', () => {
  it('says which service answers at the address and which one BamDude needs', async () => {
    health = {
      ...health, sidecar_version: '1.10.0', sidecar_required: '1.8.0', sidecar_outdated: false,
      sidecar_node_version: '26.15.1', sidecar_commit: 'ff37f0609951e6c61005244edfa9efb31219b216',
    };
    show();
    const line = await screen.findByText('API 1.10.0 (needs 1.8.0 or later) · Node.js 26.15.1 · build ff37f06');
    expect(line).toHaveAttribute('data-hint', 'ff37f0609951e6c61005244edfa9efb31219b216');
    expect(screen.queryByText(/older than this BamDude needs/)).toBeNull();
  });

  it('says the same of an older container, and that it wants rebuilding', async () => {
    health = { ...health, sidecar_version: '1.7.0', sidecar_required: '1.8.0', sidecar_outdated: true, sidecar_node_version: null, sidecar_commit: null };
    show();
    expect(await screen.findByText('API 1.7.0 (needs 1.8.0 or later)')).toBeInTheDocument();
    expect(screen.getByText(/older than this BamDude needs/)).toBeInTheDocument();
  });

  it('says that an image names no version at all', async () => {
    health = { ...health, sidecar_version: null, sidecar_required: '1.8.0', sidecar_outdated: true };
    show();
    expect(await screen.findByText('API version not reported (needs 1.8.0 or later)')).toBeInTheDocument();
  });

  it('says nothing of a service that did not answer', async () => {
    health = { healthy: false, source: 'sidecar', url: 'http://nas:3001', error: 'sidecar unreachable: ConnectError' };
    show();
    expect(await screen.findByText('Offline')).toBeInTheDocument();
    expect(screen.queryByText(/API (version|\d)/)).toBeNull();
  });

  it('offers the slicer that was found, and keeps the address when it is chosen', async () => {
    const onChange = show();
    expect(await screen.findByText('Found: version 02.09.02.65')).toBeInTheDocument();
    expect(sidecar()).toBeChecked();
    expect(screen.getByLabelText('BambuStudio API URL')).toHaveValue('http://nas:3001');

    await userEvent.click(here());
    expect(onChange).toHaveBeenCalledExactlyOnceWith('slicer_source_bambu_studio', 'installed');
    expect(screen.getByText('Folder: C:\\Program Files\\Bambu Studio')).toBeInTheDocument();
    expect(screen.getByText('Starting…')).toBeInTheDocument();
    expect(screen.queryByLabelText('BambuStudio API URL')).not.toBeInTheDocument();

    await userEvent.click(sidecar());
    expect(screen.getByLabelText('BambuStudio API URL')).toHaveValue('http://nas:3001');
  });

  it('asks again only until the slicer is ready, and tells the slicer cards of the other pages', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      saved = { source: 'installed', installed: { ...found, state: 'starting' } };
      show();
      expect(await screen.findByText('Starting…')).toBeInTheDocument();
      const asked = vi.mocked(api.getSlicerHealth).mock.calls.length;
      saved = { source: 'installed', installed: { ...found, state: 'ready' } };
      await act(() => vi.advanceTimersByTimeAsync(2_100));
      expect(await screen.findByText('Ready · v02.09.02.65')).toBeInTheDocument();
      await waitFor(() => expect(vi.mocked(api.getSlicerHealth).mock.calls.length).toBeGreaterThan(asked));
      const calls = vi.mocked(api.getSlicerSources).mock.calls.length;
      await act(() => vi.advanceTimersByTimeAsync(20_000));
      expect(api.getSlicerSources).toHaveBeenCalledTimes(calls);
    } finally {
      vi.useRealTimers();
    }
  });

  it('shows how much of the presets has arrived', async () => {
    saved = { source: 'installed', installed: { ...found, state: 'presets_downloading', downloaded_bytes: 64 * 1024 * 1024 } };
    show();
    expect(await screen.findByText('Downloading presets · 64.0 MB')).toBeInTheDocument();
    expect(screen.getByText(/downloads the presets of this version from GitHub/)).toBeInTheDocument();
  });

  it.each([
    ['offline', /GitHub did not answer/],
    ['no_release', /GitHub has no release/],
    ['disk', /could not be written to the disk/],
    ['something new', /GitHub did not answer/],
  ])('says why there are no presets (%s), and tries again', async (reason, words) => {
    saved = { source: 'installed', installed: { ...found, state: 'presets_failed', reason } };
    vi.spyOn(api, 'rescanSlicerSources').mockImplementation(async () => {
      saved = { source: 'installed', installed: { ...found, state: 'ready' } };
      return { bambu_studio: saved, orcaslicer: saved };
    });
    show();
    expect(await screen.findByText(words)).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(await screen.findByText('Ready · v02.09.02.65')).toBeInTheDocument();
  });

  it('does not let a slicer that is not there be chosen, says what to do and looks again', async () => {
    saved = { source: 'sidecar', installed: { ...found, state: 'not_found', version: null, path: null } };
    vi.spyOn(api, 'rescanSlicerSources').mockResolvedValue({
      bambu_studio: { source: 'sidecar', installed: found }, orcaslicer: { source: 'sidecar', installed: found },
    });
    show();
    expect(await screen.findByText(/Install it for all users/)).toBeInTheDocument();
    expect(here()).toBeDisabled();
    await userEvent.click(screen.getByRole('button', { name: 'Search again' }));
    expect(await screen.findByText('Found: version 02.09.02.65')).toBeInTheDocument();
    expect(here()).toBeEnabled();
  });

  it('has nothing to look for in a container', async () => {
    saved = { source: 'sidecar', installed: { ...found, state: 'unsupported_here', version: null, path: null } };
    show();
    expect(await screen.findByText(/Only for BamDude installed on Windows/)).toBeInTheDocument();
    expect(here()).toBeDisabled();
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
  });

  it('a chosen slicer that has gone can be changed back', async () => {
    saved = { source: 'installed', installed: { ...found, state: 'not_found', version: null, path: null } };
    show();
    expect(await screen.findByText(/Install it for all users/)).toBeInTheDocument();
    expect(here()).toBeChecked();
    expect(sidecar()).toBeEnabled();
    expect(screen.queryByText(/reports no percentage/)).not.toBeInTheDocument();
  });

  it('offers the installed slicer only when the sidecar does not answer', async () => {
    health = { healthy: false, source: 'sidecar', url: 'http://nas:3001', error: 'unreachable' };
    show();
    expect(await screen.findByText(/BamDude can slice with it without Docker/)).toBeInTheDocument();
  });

  it('offers nothing while the sidecar works', async () => {
    show();
    await screen.findByText('Found: version 02.09.02.65');
    await screen.findByText(/Ready · v/);
    expect(screen.queryByText(/without Docker\./, { selector: '[role=status]' })).not.toBeInTheDocument();
  });

  it('names the version BamDude was checked with when it is another one', async () => {
    saved = { source: 'installed', installed: { ...found, state: 'ready', version: '2.9.3', checked_version: '02.09.02.65' } };
    show();
    expect(await screen.findByText(/BamDude was checked with 02\.09\.02\.65/)).toBeInTheDocument();
  });

  it('shows whoever is no administrator how it is, without the folder and without a choice', async () => {
    vi.spyOn(auth, 'useAuth').mockReturnValue({ isAdmin: false, hasPermission: () => true } as unknown as ReturnType<typeof auth.useAuth>);
    health = { healthy: true, source: 'installed', url: null, state: 'ready', version: '02.09.02.65', checked_version: '02.09.02.65' };
    show('installed');
    expect(await screen.findByText('Ready · v02.09.02.65')).toBeInTheDocument();
    expect(api.getSlicerSources).not.toHaveBeenCalled();
    expect(screen.queryByText(/Folder/)).not.toBeInTheDocument();
    expect(here()).toBeDisabled();
    expect(sidecar()).toBeDisabled();
  });

  it('has every state and reason in both languages', () => {
    const states = ['off', 'starting', 'restarting', 'presets_downloading', 'presets_failed', 'not_found', 'unsafe_location', 'too_old', 'runtime_missing', 'failed', 'unsupported_here'];
    const silent = ['starting', 'presets_failed'];
    for (const lng of ['en', 'uk']) {
      for (const state of states) {
        expect(i18n.exists(`slicerSource.states.${state}`, { lng, fallbackLng: [] })).toBe(true);
        if (!silent.includes(state)) expect(i18n.exists(`slicerSource.why.${state}`, { lng, fallbackLng: [] })).toBe(true);
      }
    }
  });
});
