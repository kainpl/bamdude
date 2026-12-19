import { createPortal } from 'react-dom';
import { useNavigate } from 'react-router';
import { useTranslation } from 'react-i18next';
import { Key, LogOut, Monitor, MonitorSmartphone, Moon, Sun, UserRound } from 'lucide-react';
import { useFooterPopover } from '../hooks/useFooterPopover';
import { useTheme } from '../contexts/ThemeContext';
import { LanguageSelect } from './LanguageSelect';

const MENU_WIDTH = 240;

const ITEM_CLASS =
  'w-full flex items-center gap-2 px-3 py-2 text-sm text-left text-bambu-gray-light hover:text-white hover:bg-bambu-dark-tertiary transition-colors';

/**
 * The signed-in person's own things, from the sidebar footer, in three groups
 * set apart by a line: the interface language and the theme of this browser;
 * change the password and Connect slicer (N37); the logout. One button where
 * the language, the theme, the password key and the logout were, in the open
 * panel and on the icon rail alike. Rendered in a portal, so the scrolling
 * footer cannot clip it.
 */
export function AccountMenu({
  className,
  username,
  onChangePassword,
  onLogout,
}: {
  className: string;
  username: string;
  onChangePassword: () => void;
  onLogout: () => void;
}) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { mode, toggleMode } = useTheme();
  // The icon and the words of the NEXT mode: the button says what a click does.
  const ThemeIcon = { dark: Sun, light: Monitor, system: Moon }[mode];
  const themeSwitchTitle = t({ dark: 'nav.switchToLight', light: 'nav.switchToSystem', system: 'nav.switchToDark' }[mode]);
  const { buttonRef, menuRef, isOpen, style, toggle, close } = useFooterPopover(MENU_WIDTH);

  return (
    <>
      <button
        ref={buttonRef}
        type="button"
        onClick={toggle}
        className={`${className} ${isOpen ? '!text-bambu-green' : ''}`}
        aria-label={t('accountMenu.title')}
        data-hint={t('accountMenu.title')}
        aria-haspopup="dialog"
        aria-expanded={isOpen}
      >
        <UserRound className="w-5 h-5" />
      </button>
      {isOpen &&
        createPortal(
          // not-a-modal: popover
          <div
            ref={menuRef}
            role="dialog"
            aria-label={t('accountMenu.title')}
            style={style}
            className="z-[1000] bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg shadow-xl overflow-hidden"
          >
            <div className="px-3 py-2 text-xs text-bambu-gray border-b border-bambu-dark-tertiary truncate">{username}</div>
            <div className="px-3 pt-2 pb-1">
              <LanguageSelect id="account-menu-language" />
            </div>
            {/* Stays open: the next click goes on to the next mode. */}
            <button type="button" data-item="theme" className={ITEM_CLASS} onClick={toggleMode}>
              <ThemeIcon className="w-4 h-4" />
              {themeSwitchTitle}
            </button>
            <div role="separator" className="border-t border-bambu-dark-tertiary" />
            <button
              type="button"
              className={ITEM_CLASS}
              onClick={() => {
                close();
                onChangePassword();
              }}
            >
              <Key className="w-4 h-4" />
              {t('changePassword.title')}
            </button>
            <button
              type="button"
              className={ITEM_CLASS}
              onClick={() => {
                close();
                navigate('/connect-slicer');
              }}
            >
              <MonitorSmartphone className="w-4 h-4" />
              {t('connectSlicer.title')}
            </button>
            <div role="separator" className="border-t border-bambu-dark-tertiary" />
            <button
              type="button"
              className={ITEM_CLASS}
              onClick={() => {
                close();
                onLogout();
              }}
            >
              <LogOut className="w-4 h-4" />
              {t('nav.logout', { defaultValue: 'Logout' })}
            </button>
          </div>,
          document.body,
        )}
    </>
  );
}
