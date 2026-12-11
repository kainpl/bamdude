/**
 * The interface-text check of `npm run i18n:check` (upstream #3638): English
 * written into a component instead of the locales fails the build. These pin
 * what it reads and what it lets through; the run over the app's own sources
 * is the script itself, in CI.
 */
import { describe, it, expect } from 'vitest';
import { findHardcodedStrings } from '../../../scripts/check-i18n-parity.mjs';

const scan = (text: string, allowed = new Set<string>()) =>
  findHardcodedStrings([{ file: 'src/X.tsx', text }], allowed);

describe('findHardcodedStrings', () => {
  it('flags JSX text, shown props and toast messages', () => {
    const found = scan(
      [
        'const A = () => (',
        '  <div title="Zoom out">',
        '    <span>Set Bed Temperature</span>',
        '    <input placeholder={"Search tags"} aria-label="Search" />',
        '  </div>',
        ');',
        "showToast('Saved the file', 'success');",
        "showToast(`Failed: ${e}`, 'error');",
      ].join('\n'),
    );
    expect(found).toEqual([
      'src/X.tsx:2: title "Zoom out"',
      'src/X.tsx:3: text "Set Bed Temperature"',
      'src/X.tsx:4: aria-label "Search"',
      'src/X.tsx:4: placeholder "Search tags"',
      'src/X.tsx:7: showToast "Saved the file"',
      'src/X.tsx:8: showToast "Failed: …"',
    ]);
  });

  it('reads our hover hint and the text props of our dialogs', () => {
    const found = scan(
      [
        'const A = () => (',
        '  <>',
        "    <button data-hint=\"Turn on\" aria-label={t('smartPlugs.turnOn')} />",
        "    <ConfirmModal title=\"Delete file\" message=\"Delete it for good?\" confirmText=\"Delete\" cancelText={t('common.cancel')} />",
        '  </>',
        ');',
      ].join('\n'),
    );
    expect(found).toEqual([
      'src/X.tsx:3: data-hint "Turn on"',
      'src/X.tsx:4: confirmText "Delete"',
      'src/X.tsx:4: message "Delete it for good?"',
      'src/X.tsx:4: title "Delete file"',
    ]);
  });

  it('passes translated text, technical values and names that are the same in every language', () => {
    const text = [
      'const A = () => (',
      "  <div title={t('camera.zoomOut')}>",
      "    {t('a.b')} <span>mm</span> <span>kWh</span> <span>dBm</span> <code>/api/v1/queue</code>",
      '    <input placeholder="192.168.1.100 or printer.local" />',
      '    <input placeholder="sensor.electricity_price" />',
      '    <span>Spoolman</span> <span>PLA</span> <span>X1 Carbon</span> <span>H2D Pro</span> <span>A1 Mini</span>',
      '  </div>',
      ');',
      "showToast(t('common.saved'));",
    ].join('\n');
    expect(scan(text)).toEqual([]);
  });

  it('passes a string on the list it is given, and only that one', () => {
    const text = 'const A = () => <p><span>Kitchen shelf</span><span>Garage shelf</span></p>;';
    expect(scan(text, new Set(['Kitchen shelf']))).toEqual(['src/X.tsx:1: text "Garage shelf"']);
  });

  it('ignores .ts files', () => {
    expect(findHardcodedStrings([{ file: 'src/x.ts', text: "showToast('Saved the file')" }], new Set())).toEqual([]);
  });
});
