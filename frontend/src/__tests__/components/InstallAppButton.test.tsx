/**
 * Tests for InstallAppButton - the in-app PWA install trigger (#1460).
 */

import { describe, it, expect, vi, afterEach } from 'vitest';
import { act } from 'react';
import fs from 'node:fs';
import path from 'node:path';
import { render, screen, waitFor } from '../utils';
import userEvent from '@testing-library/user-event';
import { InstallAppButton } from '../../components/InstallAppButton';

// The page's first script: it catches the browser's offer before the app is there.
const SW_REGISTER = path.resolve(__dirname, '../../../public/sw-register.js');

afterEach(() => {
  window.__bamdudeInstallPrompt = null;
});

// Scoped so the assertion ignores unrelated buttons (e.g. a toast's dismiss).
const INSTALL_BUTTON = { name: 'Install app' } as const;

/** Build a fake beforeinstallprompt event with a controllable userChoice. */
function makeInstallPromptEvent(outcome: 'accepted' | 'dismissed') {
  // Cancelable, as the browser's own: the app suppresses Chrome's mini-infobar with it.
  const event = new Event('beforeinstallprompt', { cancelable: true }) as Event & {
    prompt: () => Promise<void>;
    userChoice: Promise<{ outcome: string; platform: string }>;
  };
  event.prompt = vi.fn().mockResolvedValue(undefined);
  event.userChoice = Promise.resolve({ outcome, platform: 'web' });
  return event;
}

describe('InstallAppButton', () => {
  it('renders nothing until the browser fires beforeinstallprompt', () => {
    render(<InstallAppButton />);
    expect(screen.queryByRole('button', INSTALL_BUTTON)).toBeNull();
  });

  it('shows the install button once beforeinstallprompt fires', async () => {
    render(<InstallAppButton />);
    await act(async () => {
      window.dispatchEvent(makeInstallPromptEvent('accepted'));
    });
    expect(await screen.findByRole('button', INSTALL_BUTTON)).toBeInTheDocument();
  });

  it('fires the captured prompt on click and hides itself afterwards', async () => {
    const user = userEvent.setup();
    const event = makeInstallPromptEvent('accepted');
    render(<InstallAppButton />);

    await act(async () => {
      window.dispatchEvent(event);
    });
    await user.click(await screen.findByRole('button', INSTALL_BUTTON));

    expect(event.prompt).toHaveBeenCalledTimes(1);
    // A captured prompt can only be used once, so the button must disappear.
    await waitFor(() =>
      expect(screen.queryByRole('button', INSTALL_BUTTON)).toBeNull()
    );
  });

  it('hides itself even when the user dismisses the prompt', async () => {
    const user = userEvent.setup();
    const event = makeInstallPromptEvent('dismissed');
    render(<InstallAppButton />);

    await act(async () => {
      window.dispatchEvent(event);
    });
    await user.click(await screen.findByRole('button', INSTALL_BUTTON));

    await waitFor(() =>
      expect(screen.queryByRole('button', INSTALL_BUTTON)).toBeNull()
    );
  });

  it('hides the button when the app reports it was installed', async () => {
    render(<InstallAppButton />);
    await act(async () => {
      window.dispatchEvent(makeInstallPromptEvent('accepted'));
    });
    expect(await screen.findByRole('button', INSTALL_BUTTON)).toBeInTheDocument();

    await act(async () => {
      window.dispatchEvent(new Event('appinstalled'));
    });
    await waitFor(() =>
      expect(screen.queryByRole('button', INSTALL_BUTTON)).toBeNull()
    );
  });
});

describe('an offer the browser makes before the sidebar is there', () => {
  it('is caught by the page’s first script', () => {
    // jsdom has no service worker, so the script only sets up its catch.
    new Function(fs.readFileSync(SW_REGISTER, 'utf8'))();
    const event = makeInstallPromptEvent('accepted');
    window.dispatchEvent(event);
    expect(window.__bamdudeInstallPrompt).toBe(event);
    expect(event.defaultPrevented).toBe(true);
  });

  it('shows the button when the sidebar comes – the browser does not offer it again', async () => {
    window.__bamdudeInstallPrompt = makeInstallPromptEvent('accepted') as never;
    render(<InstallAppButton />);
    expect(await screen.findByRole('button', INSTALL_BUTTON)).toBeInTheDocument();
  });

  it('a used offer does not come back when the button is drawn again', async () => {
    const user = userEvent.setup();
    const event = makeInstallPromptEvent('dismissed');
    const first = render(<InstallAppButton />);
    await act(async () => {
      window.dispatchEvent(event);
    });
    await user.click(await screen.findByRole('button', INSTALL_BUTTON));
    await waitFor(() => expect(screen.queryByRole('button', INSTALL_BUTTON)).toBeNull());
    first.unmount();

    // The sidebar draws its footer anew when it folds or opens.
    render(<InstallAppButton />);
    expect(screen.queryByRole('button', INSTALL_BUTTON)).toBeNull();
    expect(event.prompt).toHaveBeenCalledTimes(1);
  });
});
