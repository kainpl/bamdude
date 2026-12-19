import type { ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { useTranslation } from 'react-i18next';
import { BookOpen, CircleHelp, Keyboard } from 'lucide-react';
import { useFooterPopover } from '../hooks/useFooterPopover';
import { GitHubIcon, TelegramIcon } from './BrandIcons';

const MENU_WIDTH = 240;

const DOCS_URL = 'https://docs.bamdude.top/';
const GITHUB_URL = 'https://github.com/kainpl/bamdude';
const TELEGRAM_SUPPORT_URL = 'https://t.me/+3KQl2uNtOwo3NTgy';
const TELEGRAM_SUPPORT_NAME = 'BamDude Friends Forum';

const ITEM_CLASS =
  'w-full flex items-center gap-2 px-3 py-2 text-sm text-left text-bambu-gray-light hover:text-white hover:bg-bambu-dark-tertiary transition-colors';

/**
 * Where to find help, from the sidebar footer: the documentation, the keyboard
 * shortcuts, GitHub and the Telegram group. One button where those four icons
 * were. Rendered in a portal, so the scrolling footer cannot clip it.
 */
export function HelpMenu({ className, onShowShortcuts }: { className: string; onShowShortcuts: () => void }) {
  const { t } = useTranslation();
  const { buttonRef, menuRef, isOpen, style, toggle, close } = useFooterPopover(MENU_WIDTH);

  const link = (href: string, icon: ReactNode, label: string, hint?: string) => (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      className={ITEM_CLASS}
      data-hint={hint}
      onClick={() => close()}
    >
      {icon}
      {label}
    </a>
  );

  return (
    <>
      <button
        ref={buttonRef}
        type="button"
        onClick={toggle}
        className={`${className} ${isOpen ? '!text-bambu-green' : ''}`}
        aria-label={t('helpMenu.title')}
        data-hint={t('helpMenu.title')}
        aria-haspopup="dialog"
        aria-expanded={isOpen}
      >
        <CircleHelp className="w-5 h-5" />
      </button>
      {isOpen &&
        createPortal(
          // not-a-modal: popover
          <div
            ref={menuRef}
            role="dialog"
            aria-label={t('helpMenu.title')}
            style={style}
            className="z-[1000] bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg shadow-xl overflow-hidden"
          >
            {link(DOCS_URL, <BookOpen className="w-4 h-4" />, t('nav.docs'))}
            <button
              type="button"
              className={ITEM_CLASS}
              onClick={() => {
                close();
                onShowShortcuts();
              }}
            >
              <Keyboard className="w-4 h-4" />
              {t('nav.keyboardShortcuts')}
            </button>
            {link(GITHUB_URL, <GitHubIcon className="w-4 h-4" />, t('nav.viewOnGitHubIcon'))}
            {link(TELEGRAM_SUPPORT_URL, <TelegramIcon className="w-4 h-4" />, t('nav.telegramSupport'), TELEGRAM_SUPPORT_NAME)}
          </div>,
          document.body,
        )}
    </>
  );
}
