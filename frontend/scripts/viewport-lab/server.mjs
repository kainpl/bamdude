#!/usr/bin/env node
// Viewport Lab: the running BamDude in a frame of any size, on a port of its own.
//
//   cd frontend && npm run viewport-lab [-- --target <url>] [--port <n>] [--chrome <path>]
//
// /__lab/* is the lab (panel, probe, API); every other request, WebSocket
// upgrades included, goes to the target — Vite dev by default, or a backend
// that serves static/ itself. Nothing in BamDude changes: the proxy relaxes the
// framing rule in its own copy of each response (lib/http-rules.mjs).
// Listens on 127.0.0.1 only; see README.md.

import http from 'node:http';
import https from 'node:https';
import net from 'node:net';
import tls from 'node:tls';
import { readFile } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

import { findChrome, profileDir } from './lib/chrome.mjs';
import { injectProbe, isLabHost, labRedirect, rewriteAppHeaders, SW_KILL_SWITCH } from './lib/http-rules.mjs';
import { createLabController } from './lib/lab-api.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const HOST = '127.0.0.1';

// The lab's own files, by served path. Nothing else under /__lab is read from disk.
const LAB_FILES = {
  '/__lab/': ['panel/index.html', 'text/html; charset=utf-8'],
  '/__lab/panel.mjs': ['panel/panel.mjs', 'text/javascript; charset=utf-8'],
  '/__lab/panel.css': ['panel/panel.css', 'text/css; charset=utf-8'],
  '/__lab/probe.mjs': ['probe.mjs', 'text/javascript; charset=utf-8'],
  '/__lab/lib/media.mjs': ['lib/media.mjs', 'text/javascript; charset=utf-8'],
  '/__lab/lib/sizes.mjs': ['lib/sizes.mjs', 'text/javascript; charset=utf-8'],
  '/__lab/lib/popups.mjs': ['lib/popups.mjs', 'text/javascript; charset=utf-8'],
};

const USAGE = `Usage: npm run viewport-lab -- [--target <url>] [--port <n>] [--chrome <path>]
  --target  BamDude to show (default http://localhost:5173 — Vite dev)
  --port    the lab's own port on 127.0.0.1 (default 5199)
  --chrome  Chrome / Edge / Chromium executable for the lab window (default: found)`;

/**
 * @param {string[]} argv the arguments after the script
 * @returns {{ target: URL, port: number, chrome: string | null }}
 */
export function parseArgs(argv) {
  const options = { target: new URL('http://localhost:5173'), port: 5199, chrome: null };
  for (let i = 0; i < argv.length; i += 1) {
    const flag = argv[i];
    const value = argv[i + 1];
    if (flag === '--target') {
      let url;
      try {
        url = new URL(value);
      } catch {
        throw new Error(`--target: not a URL: ${value}`);
      }
      if (url.protocol !== 'http:' && url.protocol !== 'https:') throw new Error(`--target must be http(s): ${value}`);
      options.target = url;
      i += 1;
    } else if (flag === '--port') {
      const port = Number(value);
      if (!Number.isInteger(port) || port < 1 || port > 65535) throw new Error(`--port: not a port number: ${value}`);
      options.port = port;
      i += 1;
    } else if (flag === '--chrome') {
      if (!value) throw new Error('--chrome needs a path');
      options.chrome = value;
      i += 1;
    } else {
      throw new Error(`Unknown argument ${flag}\n${USAGE}`);
    }
  }
  return options;
}

const escapeHtml = (text) =>
  String(text).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);

function badGateway(res, target, error) {
  const body = `<!doctype html><meta charset="utf-8"><title>Viewport Lab – target not answering</title>
<body style="font:15px system-ui;background:#1a1a1a;color:#ddd;padding:2rem">
<h1 style="font-size:18px">BamDude at ${escapeHtml(target.origin)} is not answering</h1>
<p>${escapeHtml(error.code || error.message)}</p>
<p>Start it there (<code>npm run dev</code> in <code>frontend/</code> for the default), or run the lab with <code>--target &lt;url&gt;</code>. Reload this frame when it is up.</p>`;
  res.writeHead(502, { 'content-type': 'text/html; charset=utf-8', 'content-length': Buffer.byteLength(body) });
  res.end(body);
}

async function serveLabFile(res, servedPath) {
  const entry = LAB_FILES[servedPath];
  if (!entry) {
    res.writeHead(404, { 'content-type': 'text/plain' });
    res.end('Not a Viewport Lab file');
    return;
  }
  const body = await readFile(path.join(HERE, entry[0]));
  res.writeHead(200, { 'content-type': entry[1], 'content-length': body.length, 'cache-control': 'no-store' });
  res.end(body);
}

function proxyRequest(req, res, target) {
  const headers = { ...req.headers, host: target.host };
  // Only HTML is rewritten, and only an uncompressed body can be.
  delete headers['accept-encoding'];
  const client = target.protocol === 'https:' ? https : http;
  const upstream = client.request(
    {
      hostname: target.hostname,
      port: target.port || (target.protocol === 'https:' ? 443 : 80),
      method: req.method,
      path: req.url,
      headers,
    },
    (answer) => {
      const outHeaders = rewriteAppHeaders(answer.headers);
      const isHtml = /^text\/html/i.test(String(answer.headers['content-type'] || ''));
      if (!isHtml || req.method === 'HEAD') {
        res.writeHead(answer.statusCode, answer.statusMessage, outHeaders);
        answer.pipe(res);
        return;
      }
      const chunks = [];
      answer.on('data', (chunk) => chunks.push(chunk));
      answer.on('end', () => {
        const body = Buffer.from(injectProbe(Buffer.concat(chunks).toString('utf8')), 'utf8');
        delete outHeaders['transfer-encoding'];
        outHeaders['content-length'] = body.length;
        res.writeHead(answer.statusCode, answer.statusMessage, outHeaders);
        res.end(body);
      });
      answer.on('error', () => res.destroy());
    },
  );
  upstream.on('error', (error) => {
    if (res.headersSent) res.destroy();
    else badGateway(res, target, error);
  });
  req.pipe(upstream);
}

function proxyUpgrade(req, socket, head, target) {
  const port = Number(target.port || (target.protocol === 'https:' ? 443 : 80));
  const upstream =
    target.protocol === 'https:'
      ? tls.connect({ host: target.hostname, port, servername: target.hostname })
      : net.connect({ host: target.hostname, port });
  upstream.once(target.protocol === 'https:' ? 'secureConnect' : 'connect', () => {
    const lines = [`${req.method} ${req.url} HTTP/${req.httpVersion}`];
    for (let i = 0; i < req.rawHeaders.length; i += 2) {
      const name = req.rawHeaders[i];
      lines.push(`${name}: ${name.toLowerCase() === 'host' ? target.host : req.rawHeaders[i + 1]}`);
    }
    upstream.write(`${lines.join('\r\n')}\r\n\r\n`);
    if (head && head.length) upstream.write(head);
    upstream.pipe(socket);
    socket.pipe(upstream);
  });
  upstream.on('error', () => socket.destroy());
  socket.on('error', () => upstream.destroy());
  socket.on('close', () => upstream.destroy());
  upstream.on('close', () => socket.destroy());
}

/**
 * The lab's HTTP server; listening is the caller's.
 * @param {{ target: URL, controller?: { handle(req: http.IncomingMessage, res: http.ServerResponse, url: URL): Promise<void> } }} options
 *   `controller` answers /__lab/api/* (the lab window and Finger, lib/lab-api.mjs)
 */
export function createLabServer({ target, controller }) {
  const server = http.createServer(async (req, res) => {
    if (!isLabHost(req.headers.host, req.socket.localPort)) {
      res.writeHead(421, { 'content-type': 'text/plain; charset=utf-8', connection: 'close' });
      res.end(`Viewport Lab answers only at http://127.0.0.1:${req.socket.localPort}/ or http://localhost:${req.socket.localPort}/`);
      return;
    }
    try {
      const url = new URL(req.url, 'http://lab.invalid');
      if (url.pathname === '/__lab') {
        res.writeHead(302, { location: `/__lab/${url.search}` });
        res.end();
        return;
      }
      if (url.pathname.startsWith('/__lab/api/')) {
        if (controller) await controller.handle(req, res, url);
        else {
          res.writeHead(404, { 'content-type': 'text/plain' });
          res.end('No lab API here');
        }
        return;
      }
      if (url.pathname.startsWith('/__lab/')) {
        await serveLabFile(res, url.pathname);
        return;
      }
      if (url.pathname === '/sw.js') {
        res.writeHead(200, { 'content-type': 'text/javascript; charset=utf-8', 'cache-control': 'no-store' });
        res.end(SW_KILL_SWITCH);
        return;
      }
      const redirect = labRedirect({ method: req.method, url: req.url, headers: req.headers });
      if (redirect) {
        res.writeHead(302, { location: redirect });
        res.end();
        return;
      }
      proxyRequest(req, res, target);
    } catch (error) {
      if (!res.headersSent) {
        res.writeHead(500, { 'content-type': 'text/plain' });
        res.end(`Viewport Lab: ${error.message}`);
      } else res.destroy();
    }
  });
  server.on('upgrade', (req, socket, head) => {
    if (!isLabHost(req.headers.host, socket.localPort)) {
      socket.on('error', () => {});
      socket.end('HTTP/1.1 421 Misdirected Request\r\nConnection: close\r\nContent-Length: 0\r\n\r\n');
      return;
    }
    proxyUpgrade(req, socket, head, target);
  });
  return server;
}

async function main() {
  let options;
  try {
    options = parseArgs(process.argv.slice(2));
  } catch (error) {
    console.error(error.message);
    process.exit(2);
  }
  const chrome = findChrome(options.chrome);
  if (options.chrome && !chrome) console.warn(`Viewport Lab: --chrome ${options.chrome} does not exist; the lab window is off`);
  const controller = createLabController({
    chrome,
    profile: profileDir({ home: os.homedir() }),
    labOrigin: `http://${HOST}:${options.port}`,
  });
  const server = createLabServer({ target: options.target, controller });
  server.on('error', (error) => {
    console.error(
      error.code === 'EADDRINUSE'
        ? `Viewport Lab: port ${options.port} is taken – pass --port <n>`
        : `Viewport Lab: ${error.message}`,
    );
    process.exit(1);
  });
  server.listen(options.port, HOST, () => {
    console.log(`Viewport Lab → http://${HOST}:${options.port}/__lab/ (target ${options.target.origin})`);
    console.log(chrome ? `Lab window browser: ${chrome}` : 'No Chrome found: Finger is off (pass --chrome <path>)');
  });
  const stop = () => {
    controller.close();
    server.closeAllConnections();
    server.close(() => process.exit(0));
  };
  process.on('SIGINT', stop);
  process.on('SIGTERM', stop);
}

if (process.argv[1] && import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href) main();
