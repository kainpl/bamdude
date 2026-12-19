/**
 * The account menu in the sidebar footer (N37): the person's name, Change
 * password, and the way to Connect slicer.
 */

import { describe, it, expect, vi } from 'vitest';
import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { render } from '../utils';
import { AccountMenu } from '../../components/AccountMenu';

describe('AccountMenu', () => {
  it('names the person and changes the password from the menu', async () => {
    const user = userEvent.setup();
    const onChangePassword = vi.fn();
    render(<AccountMenu className="" username="sam" onChangePassword={onChangePassword} onLogout={vi.fn()} />);

    await user.click(screen.getByRole('button', { name: 'Account' }));
    expect(screen.getByRole('dialog', { name: 'Account' })).toHaveTextContent('sam');

    await user.click(screen.getByRole('button', { name: 'Change Password' }));
    expect(onChangePassword).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('opens the Connect slicer page', async () => {
    const user = userEvent.setup();
    render(<AccountMenu className="" username="sam" onChangePassword={vi.fn()} onLogout={vi.fn()} />);

    await user.click(screen.getByRole('button', { name: 'Account' }));
    await user.click(screen.getByRole('button', { name: 'Connect slicer' }));

    expect(window.location.pathname).toBe('/connect-slicer');
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('groups the language and the theme, the password and the slicer, then the logout', async () => {
    const user = userEvent.setup();
    const onLogout = vi.fn();
    render(<AccountMenu className="" username="sam" onChangePassword={vi.fn()} onLogout={onLogout} />);

    await user.click(screen.getByRole('button', { name: 'Account' }));
    const menu = screen.getByRole('dialog', { name: 'Account' });
    const items = Array.from(menu.querySelectorAll('select, button, [role="separator"]'));
    expect(items.map((el) => (el.tagName === 'SELECT' ? 'language' : el.getAttribute('role') ?? el.getAttribute('data-item') ?? el.textContent))).toEqual([
      'language',
      'theme',
      'separator',
      'Change Password',
      'Connect slicer',
      'separator',
      'Logout',
    ]);

    await user.click(screen.getByRole('button', { name: 'Logout' }));
    expect(onLogout).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('switches the theme and stays open for the next switch', async () => {
    const user = userEvent.setup();
    render(<AccountMenu className="" username="sam" onChangePassword={vi.fn()} onLogout={vi.fn()} />);

    await user.click(screen.getByRole('button', { name: 'Account' }));
    const theme = () => screen.getByRole('dialog', { name: 'Account' }).querySelector<HTMLElement>('[data-item="theme"]')!;
    const before = theme().textContent;
    await user.click(theme());

    expect(screen.getByRole('dialog', { name: 'Account' })).toBeInTheDocument();
    expect(theme().textContent).not.toBe(before);
  });
});
