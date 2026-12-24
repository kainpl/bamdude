/**
 * Password managers must not fill settings fields (upstream #3991).
 *
 * A manager took a secret box for a login and filled in the BamDude user name and password when the page
 * opened. Every password box therefore says what it is: an account's password (`current-password`,
 * `one-time-code`, or the shared `PasswordField`) or a secret that is not a login (`NO_AUTOFILL_SECRET`).
 * A bare `new-password` is not an answer: a manager offers to generate one there.
 */
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, relative } from 'node:path';
import { describe, expect, it } from 'vitest';
import { NO_AUTOFILL, NO_AUTOFILL_SECRET } from '../../utils/noAutofill';

const SRC = join(__dirname, '..', '..');
const PASSWORD_TYPE = /type=("password"|\{[^}]*'password'[^}]*\})/;
const DECLARED = /NO_AUTOFILL_SECRET|autoComplete="(current-password|one-time-code)"/;
// PasswordField's own input: its `autoComplete` prop is typed to the two account values.
const ACCOUNT_FIELD = join('components', 'PasswordField.tsx');

function sourceFiles(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return name === '__tests__' ? [] : sourceFiles(path);
    return path.endsWith('.tsx') ? [path] : [];
  });
}

function inputs(text: string): string[] {
  const found: string[] = [];
  for (let start = text.indexOf('<input'); start !== -1; start = text.indexOf('<input', start + 1)) {
    found.push(text.slice(start, text.indexOf('/>', start) + 2));
  }
  return found;
}

function inputsOf(file: string, value: string): string[] {
  const elements = inputs(readFileSync(join(SRC, file), 'utf8')).filter((candidate) => candidate.includes(value));
  if (elements.length === 0) throw new Error(`${file}: no input with ${value}`);
  return elements;
}

describe('password boxes and password managers', () => {
  it('every password box is an account password or left alone by password managers', () => {
    const undeclared: string[] = [];
    let checked = 0;
    for (const file of sourceFiles(SRC)) {
      const name = relative(SRC, file);
      for (const element of inputs(readFileSync(file, 'utf8'))) {
        if (!PASSWORD_TYPE.test(element)) continue;
        checked += 1;
        if (name !== ACCOUNT_FIELD && !DECLARED.test(element)) {
          undeclared.push(`${name}: ${element.replace(/\s+/g, ' ').slice(0, 90)}`);
        }
      }
    }
    expect(checked).toBeGreaterThan(12);
    expect(undeclared).toEqual([]);
  });

  // A manager puts the user name into the text box before the password box.
  it.each([
    ['components/AddSmartPlugModal.tsx', 'value={username}'],
    ['components/AddSmartPlugModal.tsx', 'value={ipAddress}'],
    ['components/EmailSettings.tsx', 'smtp_username'],
    ['components/GitBackupSettings.tsx', 'value={repoUrl}'],
    ['components/GitBackupSettings.tsx', 'value={apiBaseUrl}'],
    ['components/LDAPSettings.tsx', 'value={form.ldap_server_url}'],
    ['components/LDAPSettings.tsx', 'value={form.ldap_bind_dn}'],
    ['components/ManyfoldConnectionCard.tsx', 'value={url}'],
    ['components/ManyfoldConnectionCard.tsx', 'value={clientId}'],
    ['components/OIDCProviderSettings.tsx', 'value={form.client_id}'],
    ['components/ObicoSettings.tsx', 'value={mlUrl}'],
    ['pages/PrintersPage.tsx', 'value={form.ip_address}'],
    ['pages/PrintersPage.tsx', 'value={form.serial_number}'],
    ['pages/settings/NetworkPage.tsx', "value={localSettings.ha_url ?? ''}"],
    ['pages/settings/NetworkPage.tsx', "value={localSettings.mqtt_username ?? ''}"],
  ])('%s: the box beside a secret is left alone too (%s)', (file, value) => {
    for (const element of inputsOf(file, value)) expect(element).toContain('{...NO_AUTOFILL}');
  });

  it("carries each manager's own marker, and new-password on a password box", () => {
    expect(NO_AUTOFILL).toEqual({
      autoComplete: 'off',
      'data-1p-ignore': 'true',
      'data-bwignore': 'true',
      'data-lpignore': 'true',
      'data-form-type': 'other',
    });
    // Chrome fills a saved login into a password box unless it is a new one.
    expect(NO_AUTOFILL_SECRET).toEqual({ ...NO_AUTOFILL, autoComplete: 'new-password' });
  });
});
