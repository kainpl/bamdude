import { Download } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { useToast } from '../contexts/ToastContext';
import { forgetInstallPrompt, useInstallPrompt } from '../hooks/useInstallPrompt';

const DEFAULT_CLASS = 'p-2 rounded-lg hover:bg-bambu-dark-tertiary transition-colors text-bambu-gray-light hover:text-white';

/**
 * Sidebar-footer button that installs BamDude as a PWA.
 *
 * Chrome for Android removed the automatic install banner in Chrome 108, so
 * without an in-app trigger the only install path on Android is a buried
 * browser-menu item (#1460). This button re-fires the captured
 * `beforeinstallprompt` event on click. It renders nothing when the browser has
 * no pending prompt - already installed, unsupported browser, or iOS Safari
 * (which has no programmatic install at all).
 *
 * The capture itself lives in `/sw-register.js` and `useInstallPrompt` because the sidebar asks the
 * same question when laying out its icon rows.
 */
export function InstallAppButton({ className = DEFAULT_CLASS }: { className?: string }) {
  const { t } = useTranslation();
  const { showToast } = useToast();
  const promptEvent = useInstallPrompt();

  if (!promptEvent) {
    return null;
  }

  const handleInstall = async () => {
    await promptEvent.prompt();
    const { outcome } = await promptEvent.userChoice;
    // A captured prompt can only be used once; hide either way until the
    // browser fires a fresh beforeinstallprompt.
    forgetInstallPrompt();
    if (outcome === 'accepted') {
      showToast(t('nav.installAppSuccess'), 'success');
    }
  };

  return (
    <button
      onClick={handleInstall}
      className={className}
      data-hint={t('nav.installApp')}
      aria-label={t('nav.installApp')}
    >
      <Download className="w-5 h-5" />
    </button>
  );
}
