import { useSyncExternalStore } from 'react';

// The beforeinstallprompt event is not in the standard TS DOM lib.
export interface BeforeInstallPromptEvent extends Event {
  readonly platforms: string[];
  prompt: () => Promise<void>;
  readonly userChoice: Promise<{ outcome: 'accepted' | 'dismissed'; platform: string }>;
}

declare global {
  interface Window {
    /** The browser's install offer, held for the app (set first by `/sw-register.js`). */
    __bamdudeInstallPrompt?: BeforeInstallPromptEvent | null;
  }
}

/** Announced whenever the held offer changes – by `/sw-register.js` and by this module. */
const CHANGED = 'bamdude:install-prompt';

function hold(event: BeforeInstallPromptEvent | null) {
  window.__bamdudeInstallPrompt = event;
  window.dispatchEvent(new Event(CHANGED));
}

function subscribe(onChange: () => void) {
  // The page's first script catches the offer that comes before the app; these
  // catch a later one too where that script did not run.
  const onOffer = (e: Event) => {
    // Suppress Chrome's own mini-infobar (desktop) so the button is the
    // single, predictable install entry point.
    e.preventDefault();
    hold(e as BeforeInstallPromptEvent);
  };
  const onInstalled = () => hold(null);
  window.addEventListener('beforeinstallprompt', onOffer);
  window.addEventListener('appinstalled', onInstalled);
  window.addEventListener(CHANGED, onChange);
  return () => {
    window.removeEventListener('beforeinstallprompt', onOffer);
    window.removeEventListener('appinstalled', onInstalled);
    window.removeEventListener(CHANGED, onChange);
  };
}

const heldOffer = () => window.__bamdudeInstallPrompt ?? null;

/**
 * Whether the browser is currently offering to install BamDude as a PWA.
 *
 * Its own module because the sidebar has to know whether the install button
 * will draw ANYTHING before it lays out its icon rows — and in most sessions it
 * will not (already installed, unsupported browser, iOS Safari, which has no
 * programmatic install at all). Counting a button that renders null would leave
 * a hole in a row.
 *
 * The offer is one held value, not a copy per caller: the browser makes it once
 * per page load, often before the sidebar is there (`/sw-register.js` catches
 * it then), and once used it is gone for every caller at once.
 */
export function useInstallPrompt(): BeforeInstallPromptEvent | null {
  return useSyncExternalStore(subscribe, heldOffer);
}

/** A captured offer can be used once: after its prompt it is gone, here and in the sidebar's count. */
export function forgetInstallPrompt() {
  hold(null);
}
