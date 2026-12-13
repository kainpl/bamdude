import { createPortal } from 'react-dom';
import { useNavigate } from 'react-router';
import { useTranslation } from 'react-i18next';
import { Key, MonitorSmartphone, UserRound } from 'lucide-react';
import { useFooterPopover } from '../hooks/useFooterPopover';

const MENU_WIDTH = 220;

const ITEM_CLASS =
  'w-full flex items-center gap-2 px-3 py-2 text-sm text-left text-bambu-gray-light hover:text-white hover:bg-bambu-dark-tertiary transition-colors';

/**
 * The signed-in person's own things, from the sidebar footer: change the
 * password and Connect slicer (N37). One button where the password key was,
 * so the footer row keeps its width. Rendered in a portal, so the scrolling
 * footer cannot clip it.
 */
export function AccountMenu({
  className,
  username,
  onChangePassword,
}: {
  className: string;
  username: string;
  onChangePassword: () => void;
}) {
  const { t } = useTranslation();
  const navigate = useNavigate();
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
          </div>,
          document.body,
        )}
    </>
  );
}
