import { createPortal } from 'react-dom';
import { useTranslation } from 'react-i18next';
import { Globe } from 'lucide-react';
import { LanguageSelect } from './LanguageSelect';
import { useFooterPopover } from '../hooks/useFooterPopover';

const MENU_WIDTH = 240;

/**
 * The sidebar footer's language button: every person picks the interface
 * language of their browser here, with no permission. Rendered in a portal,
 * so the scrolling footer cannot clip it.
 */
export function LanguageMenu({ className }: { className: string }) {
  const { t } = useTranslation();
  const { buttonRef, menuRef, isOpen, style, toggle } = useFooterPopover(MENU_WIDTH);

  return (
    <>
      <button
        ref={buttonRef}
        type="button"
        onClick={toggle}
        className={`${className} ${isOpen ? '!text-bambu-green' : ''}`}
        aria-label={t('languageMenu.label')}
        data-hint={t('languageMenu.label')}
        aria-haspopup="dialog"
        aria-expanded={isOpen}
      >
        <Globe className="w-5 h-5" />
      </button>
      {isOpen &&
        createPortal(
          // not-a-modal: popover
          <div
            ref={menuRef}
            role="dialog"
            aria-label={t('languageMenu.label')}
            style={style}
            className="z-[1000] bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg shadow-xl p-3"
          >
            <LanguageSelect id="language-menu-select" />
          </div>,
          document.body,
        )}
    </>
  );
}
