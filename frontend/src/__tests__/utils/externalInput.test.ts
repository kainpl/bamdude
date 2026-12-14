/**
 * A person's names and links of the external inputs (upstream #3874): keyed by the stored
 * index (255, 0..8), asked by the global tray id through utils/trayIds; a link is opened only
 * when a browser opens it as written, http(s) only.
 */
import { describe, it, expect } from 'vitest';
import { externalInputLink, externalInputName, externalInputNameAt, safeExternalLink } from '../../utils/externalInput';

const settings = {
  0: { name: 'Dryer', link: 'http://192.168.1.40/' },
  1: { name: '  ', link: 'javascript:alert(1)' },
  3: { name: 'Ext-4 buffer', link: null },
};

describe('externalInputName', () => {
  it('reads the input by its stored index, from the global tray id', () => {
    expect(externalInputName(settings, 254)).toBe('Dryer');
    // A direct rack's 248 is stored as index 3.
    expect(externalInputName(settings, 248)).toBe('Ext-4 buffer');
    expect(externalInputNameAt(settings, 3)).toBe('Ext-4 buffer');
  });

  it('keeps the default label for a blank or missing name', () => {
    expect(externalInputName(settings, 255)).toBeUndefined();
    expect(externalInputName(settings, 247)).toBeUndefined();
    expect(externalInputName(undefined, 254)).toBeUndefined();
  });
});

describe('safeExternalLink', () => {
  it.each([
    'http://192.168.1.40/',
    'https://dryer.lan:8443/ui',
    'http://[2001:db8::1]:8080/',
    'HTTP://Feeder.Local/',
  ])('opens %s', (link) => {
    expect(safeExternalLink(link)).not.toBeNull();
  });

  it.each([
    'javascript:alert(1)',
    'data:text/html,x',
    'ftp://nas.local/',
    'printer.local',
    'http://exa mple.com/',
    'http://example.com\\@evil.com/',
    'http://192.168.1/',
    'http://0x7f000001/',
    'http://host:0/',
    'http://host:70000/',
    'http://[fe80::1%25eth0]/',
    'http://a​b.com/',
  ])('refuses %s', (link) => {
    expect(safeExternalLink(link)).toBeNull();
  });

  it('never hands a stored link a browser would run', () => {
    expect(externalInputLink(settings, 254)).toBe('http://192.168.1.40/');
    expect(externalInputLink(settings, 255)).toBeNull();
    expect(externalInputLink(settings, 248)).toBeNull();
  });
});
