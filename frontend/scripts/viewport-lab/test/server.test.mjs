import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';
import net from 'node:net';
import { randomBytes } from 'node:crypto';

import { createLabServer, parseArgs } from '../server.mjs';
import { PROBE_TAG, SW_KILL_SWITCH } from '../lib/http-rules.mjs';

const BINARY = randomBytes(4096);
const listen = (server) => new Promise((resolve) => server.listen(0, '127.0.0.1', () => resolve(server.address().port)));
const close = (server) => new Promise((resolve) => server.close(resolve));

let target;
let targetPort;
let targetRequests = 0;
let lab;
let labPort;

before(async () => {
  target = http.createServer((req, res) => {
    targetRequests += 1;
    if (req.url === '/') {
      res.writeHead(200, {
        'content-type': 'text/html; charset=utf-8',
        'content-security-policy': "default-src 'self'; frame-ancestors 'none';",
        'x-frame-options': 'SAMEORIGIN',
      });
      res.end('<html><head><title>app</title></head><body>ok ✓</body></html>');
    } else if (req.url === '/bin') {
      res.writeHead(200, { 'content-type': 'application/octet-stream' });
      res.end(BINARY);
    } else if (req.url === '/headers') {
      res.writeHead(200, { 'content-type': 'application/json' });
      res.end(JSON.stringify(req.headers));
    } else {
      res.writeHead(404);
      res.end();
    }
  });
  target.on('upgrade', (req, socket) => {
    socket.write('HTTP/1.1 101 Switching Protocols\r\nUpgrade: echo\r\nConnection: Upgrade\r\n\r\n');
    socket.pipe(socket);
  });
  targetPort = await listen(target);
  lab = createLabServer({ target: new URL(`http://127.0.0.1:${targetPort}`) });
  labPort = await listen(lab);
});

after(async () => {
  lab.closeAllConnections();
  target.closeAllConnections();
  await close(lab);
  await close(target);
});

const get = (port, path, headers = {}) =>
  new Promise((resolve, reject) => {
    http
      .get({ host: '127.0.0.1', port, path, headers }, (res) => {
        const chunks = [];
        res.on('data', (chunk) => chunks.push(chunk));
        res.on('end', () => resolve({ res, body: Buffer.concat(chunks) }));
      })
      .on('error', reject);
  });

test('the app page comes back framable by the lab, with the probe first in its head', async () => {
  const { res, body } = await get(labPort, '/');
  const html = body.toString('utf8');
  assert.equal(html, `<html><head>${PROBE_TAG}<title>app</title></head><body>ok ✓</body></html>`);
  assert.equal(Number(res.headers['content-length']), body.length);
  assert.equal(res.headers['content-security-policy'], "default-src 'self'; frame-ancestors 'self';");
  assert.equal(res.headers['x-frame-options'], undefined);
});

test('anything that is not HTML passes through byte for byte', async () => {
  const { body } = await get(labPort, '/bin');
  assert.ok(body.equals(BINARY));
});

test('the target is asked for uncompressed bodies, under its own host name', async () => {
  const { body } = await get(labPort, '/headers', { 'accept-encoding': 'gzip, br' });
  const seen = JSON.parse(body.toString('utf8'));
  assert.equal(seen['accept-encoding'], undefined);
  assert.equal(seen.host, `127.0.0.1:${targetPort}`);
});

test('the lab origin gets a service worker that removes itself', async () => {
  const { res, body } = await get(labPort, '/sw.js');
  assert.match(res.headers['content-type'], /javascript/);
  assert.equal(body.toString('utf8'), SW_KILL_SWITCH);
});

test('an address typed into the lab port opens the lab holding it', async () => {
  const { res } = await get(labPort, '/printers?x=1', {
    'sec-fetch-dest': 'document',
    'sec-fetch-mode': 'navigate',
    'sec-fetch-site': 'none',
  });
  assert.equal(res.statusCode, 302);
  assert.equal(res.headers.location, '/__lab/?path=%2Fprinters%3Fx%3D1');
});

test('the lab serves its own panel and refuses files it does not list', async () => {
  const panel = await get(labPort, '/__lab/');
  assert.equal(panel.res.statusCode, 200);
  assert.match(panel.res.headers['content-type'], /text\/html/);
  assert.equal((await get(labPort, '/__lab/probe.mjs')).res.statusCode, 200);
  assert.equal((await get(labPort, '/__lab/lib/media.mjs')).res.statusCode, 200);
  assert.equal((await get(labPort, '/__lab/lib/popups.mjs')).res.statusCode, 200);
  assert.equal((await get(labPort, '/__lab/../server.mjs')).res.statusCode, 404);
  assert.equal((await get(labPort, '/__lab/server.mjs')).res.statusCode, 404);
});

test('a WebSocket upgrade is piped both ways', async () => {
  const socket = net.connect(labPort, '127.0.0.1');
  await new Promise((resolve) => socket.once('connect', resolve));
  socket.write(`GET /api/v1/ws HTTP/1.1\r\nHost: 127.0.0.1:${labPort}\r\nUpgrade: echo\r\nConnection: Upgrade\r\n\r\n`);
  let received = '';
  socket.on('data', (chunk) => {
    received += chunk.toString('utf8');
    if (received.includes('\r\n\r\n') && !received.includes('ping')) socket.write('ping');
  });
  await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error(`no echo: ${JSON.stringify(received)}`)), 3000);
    socket.on('data', () => {
      if (received.endsWith('ping')) {
        clearTimeout(timer);
        resolve();
      }
    });
  });
  assert.match(received, /^HTTP\/1\.1 101/);
  socket.destroy();
});

test('a request under another host name is refused before the lab or the app sees it (DNS rebinding)', async () => {
  const seen = targetRequests;
  for (const path of ['/', '/headers', '/__lab/', '/__lab/api/state', '/sw.js']) {
    const { res } = await get(labPort, path, { host: `evil.example:${labPort}` });
    assert.equal(res.statusCode, 421, path);
  }
  const typed = { host: 'evil.example', 'sec-fetch-dest': 'document', 'sec-fetch-mode': 'navigate', 'sec-fetch-site': 'none' };
  assert.equal((await get(labPort, '/printers', typed)).res.statusCode, 421);
  assert.equal(targetRequests, seen);
});

test('the lab answers under its own names, 127.0.0.1 and localhost', async () => {
  assert.equal((await get(labPort, '/__lab/')).res.statusCode, 200);
  assert.equal((await get(labPort, '/__lab/', { host: `localhost:${labPort}` })).res.statusCode, 200);
  assert.equal((await get(labPort, '/headers', { host: `localhost:${labPort}` })).res.statusCode, 200);
});

test('a WebSocket upgrade under another host name is refused and never reaches the app', async () => {
  let upgrades = 0;
  const count = () => {
    upgrades += 1;
  };
  target.on('upgrade', count);
  try {
    const socket = net.connect(labPort, '127.0.0.1');
    await new Promise((resolve) => socket.once('connect', resolve));
    socket.write(`GET /api/v1/ws HTTP/1.1\r\nHost: evil.example:${labPort}\r\nUpgrade: echo\r\nConnection: Upgrade\r\n\r\n`);
    const received = await new Promise((resolve, reject) => {
      let text = '';
      const timer = setTimeout(() => reject(new Error(`still open: ${JSON.stringify(text)}`)), 3000);
      socket.on('data', (chunk) => {
        text += chunk.toString('utf8');
      });
      socket.on('close', () => {
        clearTimeout(timer);
        resolve(text);
      });
    });
    assert.match(received, /^HTTP\/1\.1 421 /);
    assert.equal(upgrades, 0);
  } finally {
    target.off('upgrade', count);
  }
});

test('a target that is not running is a readable page naming it, and the lab keeps serving', async () => {
  const spare = http.createServer();
  const sparePort = await listen(spare);
  await close(spare);
  const orphan = createLabServer({ target: new URL(`http://127.0.0.1:${sparePort}`) });
  const orphanPort = await listen(orphan);
  try {
    const { res, body } = await get(orphanPort, '/');
    assert.equal(res.statusCode, 502);
    assert.match(res.headers['content-type'], /text\/html/);
    assert.match(body.toString('utf8'), new RegExp(`127\\.0\\.0\\.1:${sparePort}`));
    assert.equal((await get(orphanPort, '/__lab/')).res.statusCode, 200);
  } finally {
    orphan.closeAllConnections();
    await close(orphan);
  }
});

test('arguments: defaults, overrides and a refusal for nonsense', () => {
  assert.deepEqual(parseArgs([]), { target: new URL('http://localhost:5173'), port: 5199, chrome: null });
  const custom = parseArgs(['--target', 'http://127.0.0.1:8000', '--port', '5198', '--chrome', 'C:/x/chrome.exe']);
  assert.equal(custom.target.href, 'http://127.0.0.1:8000/');
  assert.equal(custom.port, 5198);
  assert.equal(custom.chrome, 'C:/x/chrome.exe');
  assert.throws(() => parseArgs(['--port', 'abc']), /port/);
  assert.throws(() => parseArgs(['--target', 'ftp://x']), /target/);
  assert.throws(() => parseArgs(['--what']), /--what/);
});
