/**
 * The interface language of one browser: every person picks it from the
 * sidebar's account menu, with no permission. It never writes the system
 * language, the API answers refusals in it, and «As the system» returns the
 * browser to the system language.
 */

import { describe, it, expect, beforeEach, afterEach } from 'vitest';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { server } from '../mocks/server';
import { AccountMenu } from '../../components/AccountMenu';
import { api } from '../../api/client';
import i18n from '../../i18n';

const CHOICE_KEY = 'bamdude_interface_language';
const menu = () => <AccountMenu className="icon" username="sam" onChangePassword={() => {}} onLogout={() => {}} />;

describe('the interface language of one browser', () => {
  let settingsWrites = 0;

  beforeEach(async () => {
    localStorage.removeItem(CHOICE_KEY);
    settingsWrites = 0;
    await i18n.changeLanguage('en');
    server.use(
      http.get('/api/v1/settings/ui-preferences', () => HttpResponse.json({ language: 'en' })),
      http.patch('/api/v1/settings/', () => {
        settingsWrites += 1;
        return HttpResponse.json({});
      }),
      http.put('/api/v1/settings/', () => {
        settingsWrites += 1;
        return HttpResponse.json({});
      }),
    );
  });

  afterEach(async () => {
    localStorage.removeItem(CHOICE_KEY);
    await i18n.changeLanguage('en');
  });

  it('switches this browser only and never writes the system language', async () => {
    render(menu());
    fireEvent.click(screen.getByRole('button', { name: 'Account' }));
    const select = await screen.findByRole('combobox', { name: 'Language' });
    expect(select).toHaveFocus();
    expect(select).toHaveValue('');

    fireEvent.change(select, { target: { value: 'uk' } });

    await waitFor(() => expect(i18n.language).toBe('uk'));
    expect(localStorage.getItem(CHOICE_KEY)).toBe('uk');
    expect(settingsWrites).toBe(0);
  });

  it('returns the browser to the system language', async () => {
    localStorage.setItem(CHOICE_KEY, 'uk');
    await i18n.changeLanguage('uk');
    render(menu());
    fireEvent.click(screen.getByRole('button', { name: 'Обліковий запис' }));
    const select = await screen.findByRole('combobox', { name: 'Мова' });
    expect(select).toHaveValue('uk');
    await screen.findByRole('option', { name: 'Як у системі (English)' });

    fireEvent.change(select, { target: { value: '' } });

    await waitFor(() => expect(i18n.language).toBe('en'));
    expect(localStorage.getItem(CHOICE_KEY)).toBeNull();
    expect(settingsWrites).toBe(0);
  });

  it('closes on Escape and gives the focus back to its button', async () => {
    render(menu());
    const trigger = screen.getByRole('button', { name: 'Account' });
    fireEvent.click(trigger);
    await screen.findByRole('dialog', { name: 'Account' });

    fireEvent.keyDown(document, { key: 'Escape' });

    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Account' })).toBeNull());
    expect(trigger).toHaveFocus();
  });

  it('names the chosen language on API calls, and only a language it has', async () => {
    const named: (string | null)[] = [];
    server.use(
      http.get('/api/v1/settings/ui-preferences', ({ request }) => {
        named.push(request.headers.get('X-BamDude-Language'));
        return HttpResponse.json({});
      }),
    );

    await api.getUiPreferences();
    localStorage.setItem(CHOICE_KEY, 'uk');
    await api.getUiPreferences();
    localStorage.setItem(CHOICE_KEY, 'xx');
    await api.getUiPreferences();

    expect(named).toEqual([null, 'uk', null]);
  });
});
