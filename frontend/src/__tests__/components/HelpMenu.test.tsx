/**
 * The help menu in the sidebar footer: the documentation, the keyboard
 * shortcuts, GitHub and the Telegram group, in one button.
 */

import { describe, it, expect, vi } from 'vitest';
import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { render } from '../utils';
import { HelpMenu } from '../../components/HelpMenu';

describe('HelpMenu', () => {
  it('holds the documentation, the shortcuts, GitHub and Telegram', async () => {
    const user = userEvent.setup();
    render(<HelpMenu className="" onShowShortcuts={vi.fn()} />);

    await user.click(screen.getByRole('button', { name: 'Help' }));
    const menu = screen.getByRole('dialog', { name: 'Help' });
    const items = Array.from(menu.querySelectorAll('a, button')).map((el) => el.textContent);
    expect(items).toEqual(['Documentation', 'Keyboard shortcuts (?)', 'View on GitHub', 'Telegram support group']);

    expect(screen.getByRole('link', { name: 'Documentation' })).toHaveAttribute('href', 'https://docs.bamdude.top/');
    expect(screen.getByRole('link', { name: 'View on GitHub' })).toHaveAttribute('href', 'https://github.com/kainpl/bamdude');
    for (const link of screen.getAllByRole('link')) {
      expect(link).toHaveAttribute('target', '_blank');
      expect(link).toHaveAttribute('rel', 'noopener noreferrer');
    }
  });

  it('opens the keyboard shortcuts and closes', async () => {
    const user = userEvent.setup();
    const onShowShortcuts = vi.fn();
    render(<HelpMenu className="" onShowShortcuts={onShowShortcuts} />);

    await user.click(screen.getByRole('button', { name: 'Help' }));
    await user.click(screen.getByRole('button', { name: 'Keyboard shortcuts (?)' }));

    expect(onShowShortcuts).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole('dialog')).toBeNull();
  });
});
