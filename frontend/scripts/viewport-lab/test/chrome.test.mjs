import { test } from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';

import { chromeCandidates, findChrome, LabWindow, profileDir } from '../lib/chrome.mjs';

test('the lab profile lives in the user cache of each platform', () => {
  assert.equal(
    profileDir({ platform: 'win32', env: { LOCALAPPDATA: 'C:\\Users\\x\\AppData\\Local' }, home: 'C:\\Users\\x' }),
    'C:\\Users\\x\\AppData\\Local\\bamdude-viewport-lab\\profile',
  );
  assert.equal(
    profileDir({ platform: 'win32', env: {}, home: 'C:\\Users\\x' }),
    'C:\\Users\\x\\AppData\\Local\\bamdude-viewport-lab\\profile',
  );
  assert.equal(
    profileDir({ platform: 'darwin', env: {}, home: '/Users/x' }),
    '/Users/x/Library/Caches/bamdude-viewport-lab/profile',
  );
  assert.equal(
    profileDir({ platform: 'linux', env: { XDG_CACHE_HOME: '/tmp/cache' }, home: '/home/x' }),
    '/tmp/cache/bamdude-viewport-lab/profile',
  );
  assert.equal(profileDir({ platform: 'linux', env: {}, home: '/home/x' }), '/home/x/.cache/bamdude-viewport-lab/profile');
});

test('Windows install roots are read whatever the case of their variable names', () => {
  const candidates = chromeCandidates({ platform: 'win32', env: { PROGRAMFILES: 'C:\\PF', localappdata: 'C:\\L' } });
  assert.equal(candidates[0], 'C:\\PF\\Google\\Chrome\\Application\\chrome.exe');
  assert.ok(candidates.includes('C:\\L\\Google\\Chrome\\Application\\chrome.exe'));
  assert.ok(candidates.includes('C:\\PF\\Microsoft\\Edge\\Application\\msedge.exe'));
});

test('an asked-for browser is used only if it exists; otherwise the first one found', () => {
  const only = (...present) => (candidate) => present.includes(candidate);
  const where = { platform: 'linux', env: {} };
  assert.equal(findChrome('/opt/chrome', { ...where, exists: only('/opt/chrome') }), '/opt/chrome');
  assert.equal(findChrome('/opt/missing', { ...where, exists: only('/usr/bin/chromium') }), null);
  assert.equal(findChrome(null, { ...where, exists: only('/usr/bin/chromium', '/snap/bin/chromium') }), '/usr/bin/chromium');
  assert.equal(findChrome(null, { ...where, exists: only() }), null);
});

const chrome = findChrome(null);

test('Finger is Chrome’s own touch emulation: hover and pointer switch with it', { skip: !chrome && 'no Chrome here' }, async () => {
  const page = http.createServer((req, res) => {
    res.writeHead(200, { 'content-type': 'text/html' });
    res.end('<!doctype html><title>lab</title><iframe srcdoc="<p>app</p>"></iframe>');
  });
  await new Promise((resolve) => page.listen(0, '127.0.0.1', resolve));
  const profile = mkdtempSync(path.join(tmpdir(), 'viewport-lab-test-'));
  const token = 'test-token';
  const url = `http://127.0.0.1:${page.address().port}/__lab/?window=${token}`;
  const window = await LabWindow.open({ exe: chrome, profile, url, token, headless: true });
  const pointer = "[matchMedia('(pointer: coarse)').matches, matchMedia('(hover: none)').matches, frames[0].matchMedia('(pointer: coarse)').matches]";
  try {
    await new Promise((resolve) => setTimeout(resolve, 300));
    assert.deepEqual(await window.evaluate(pointer), [false, false, false]);
    await window.setFinger(true);
    assert.equal(window.finger, true);
    assert.deepEqual(await window.evaluate(pointer), [true, true, true]);
    await window.setFinger(false);
    assert.deepEqual(await window.evaluate(pointer), [false, false, false]);
  } finally {
    window.close();
    page.closeAllConnections();
    page.close();
    await new Promise((resolve) => setTimeout(resolve, 500));
    rmSync(profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
  }
});
