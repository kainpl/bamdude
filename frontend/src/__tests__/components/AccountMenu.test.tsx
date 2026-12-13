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
    render(<AccountMenu className="" username="sam" onChangePassword={onChangePassword} />);

    await user.click(screen.getByRole('button', { name: 'Account' }));
    expect(screen.getByRole('dialog', { name: 'Account' })).toHaveTextContent('sam');

    await user.click(screen.getByRole('button', { name: 'Change Password' }));
    expect(onChangePassword).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('opens the Connect slicer page', async () => {
    const user = userEvent.setup();
    render(<AccountMenu className="" username="sam" onChangePassword={vi.fn()} />);

    await user.click(screen.getByRole('button', { name: 'Account' }));
    await user.click(screen.getByRole('button', { name: 'Connect slicer' }));

    expect(window.location.pathname).toBe('/connect-slicer');
    expect(screen.queryByRole('dialog')).toBeNull();
  });
});
