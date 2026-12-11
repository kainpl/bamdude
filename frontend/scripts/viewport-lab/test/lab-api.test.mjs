import { test } from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';

import { createLabController } from '../lib/lab-api.mjs';
import { createLabServer } from '../server.mjs';

const LAB = 'http://127.0.0.1:5199';
const FROM_LAB = { origin: LAB, 'sec-fetch-site': 'same-origin' };

function stubWindow() {
  const closers = [];
  const window = {
    isOpen: true,
    finger: false,
    focused: 0,
    async setFinger(on) {
      this.finger = on;
    },
    async focus() {
      this.focused += 1;
    },
    onClose(callback) {
      closers.push(callback);
    },
    close() {
      this.isOpen = false;
    },
    vanish() {
      this.isOpen = false;
      for (const callback of closers) callback();
    },
  };
  return window;
}

async function labWith(options) {
  const opened = [];
  const controller = createLabController({
    profile: '/tmp/profile',
    labOrigin: LAB,
    openWindow: async (args) => {
      opened.push(args);
      return options.window;
    },
    ...options,
  });
  const server = createLabServer({ target: new URL('http://127.0.0.1:9'), controller });
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  const call = (method, path, body, headers = {}) =>
    new Promise((resolve, reject) => {
      const text = body === undefined ? '' : JSON.stringify(body);
      const req = http.request(
        { host: '127.0.0.1', port: server.address().port, method, path: `/__lab/api/${path}`, headers: { ...headers, 'content-length': Buffer.byteLength(text) } },
        (res) => {
          const chunks = [];
          res.on('data', (chunk) => chunks.push(chunk));
          res.on('end', () => resolve({ status: res.statusCode, data: JSON.parse(Buffer.concat(chunks).toString('utf8')) }));
        },
      );
      req.on('error', reject);
      req.end(text);
    });
  const stop = () => new Promise((resolve) => server.close(resolve));
  return { call, opened, stop };
}

test('without a lab window an ordinary tab sees Finger off and Chrome found', async () => {
  const lab = await labWith({ chrome: '/usr/bin/chromium' });
  try {
    assert.deepEqual((await lab.call('GET', 'state')).data, { chromeFound: true, labWindow: false, finger: false });
  } finally {
    await lab.stop();
  }
});

test('another site cannot ask the lab to open a window', async () => {
  const lab = await labWith({ chrome: '/usr/bin/chromium', window: stubWindow() });
  try {
    assert.equal((await lab.call('POST', 'window', {}, { 'sec-fetch-site': 'cross-site' })).status, 403);
    assert.equal((await lab.call('POST', 'window', {}, { origin: 'https://example.com' })).status, 403);
    // A page rebound to 127.0.0.1 (DNS rebinding) is same-origin to the browser,
    // but its Origin names its own host – and a POST always carries an Origin.
    assert.equal((await lab.call('POST', 'window', {}, { 'sec-fetch-site': 'same-origin' })).status, 403);
    const rebound = { origin: 'http://evil.example:5199', 'sec-fetch-site': 'same-origin' };
    assert.equal((await lab.call('POST', 'window', {}, rebound)).status, 403);
    assert.equal((await lab.call('POST', 'window', {}, { origin: 'http://127.0.0.1:5198' })).status, 403);
    assert.equal((await lab.call('POST', 'window', {}, { origin: 'null' })).status, 403);
    assert.equal(lab.opened.length, 0);
  } finally {
    await lab.stop();
  }
});

test('the lab opened as localhost may ask too', async () => {
  const lab = await labWith({ chrome: '/usr/bin/chromium', window: stubWindow() });
  try {
    assert.equal((await lab.call('POST', 'window', {}, { origin: 'http://localhost:5199' })).status, 200);
    assert.equal(lab.opened.length, 1);
  } finally {
    await lab.stop();
  }
});

test('with no browser the lab says how to name one', async () => {
  const lab = await labWith({ chrome: null });
  try {
    const answer = await lab.call('POST', 'window', {}, FROM_LAB);
    assert.equal(answer.data.ok, false);
    assert.match(answer.data.reason, /--chrome/);
  } finally {
    await lab.stop();
  }
});

test('the lab window opens on the same page and size, and only it may switch Finger', async () => {
  const window = stubWindow();
  const lab = await labWith({ chrome: '/usr/bin/chromium', window });
  try {
    const opened = await lab.call('POST', 'window', { path: '/printers', width: 390, height: 844 }, { origin: LAB });
    assert.deepEqual(opened.data, { ok: true });
    const url = new URL(lab.opened[0].url);
    const token = url.searchParams.get('window');
    assert.equal(url.origin + url.pathname, `${LAB}/__lab/`);
    assert.equal(url.searchParams.get('path'), '/printers');
    assert.equal(url.searchParams.get('width'), '390');
    assert.equal(lab.opened[0].token, token);

    assert.equal((await lab.call('GET', `state?window=${token}`)).data.labWindow, true);
    assert.equal((await lab.call('GET', 'state?window=other')).data.labWindow, false);

    assert.equal((await lab.call('POST', 'finger', { on: true, window: 'other' }, FROM_LAB)).status, 409);
    assert.deepEqual((await lab.call('POST', 'finger', { on: true, window: token }, FROM_LAB)).data, { finger: true });
    assert.equal(window.finger, true);
    assert.equal((await lab.call('GET', 'state')).data.finger, true);

    await lab.call('POST', 'window', {}, FROM_LAB);
    assert.equal(lab.opened.length, 1, 'an open lab window is brought forward, not opened twice');
    assert.equal(window.focused, 1);

    window.vanish();
    assert.equal((await lab.call('GET', `state?window=${token}`)).data.labWindow, false);
    assert.equal((await lab.call('POST', 'finger', { on: false, window: token }, FROM_LAB)).status, 409);
  } finally {
    await lab.stop();
  }
});

test('a path that leaves the lab origin is not passed to the window', async () => {
  const lab = await labWith({ chrome: '/usr/bin/chromium', window: stubWindow() });
  try {
    await lab.call('POST', 'window', { path: '//evil.example/x' }, FROM_LAB);
    assert.equal(new URL(lab.opened[0].url).searchParams.get('path'), null);
  } finally {
    await lab.stop();
  }
});
