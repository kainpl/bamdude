// The lab window: a Chrome the lab starts with its own profile and drives over
// the DevTools Protocol, so Finger is Chrome's own touch emulation — the same
// one DevTools' device mode uses — and never a JS imitation in the page.
//
// Chrome 136+ refuses remote debugging on the default profile, hence a profile
// of the lab's own, kept in the user's cache so a sign-in to BamDude there
// survives between runs. The debugging port is Chrome's default 127.0.0.1.

import { spawn } from 'node:child_process';
import { existsSync, mkdirSync, readFileSync, rmSync } from 'node:fs';
import path from 'node:path';

const envValue = (env, name) => {
  const key = Object.keys(env).find((k) => k.toLowerCase() === name.toLowerCase());
  return key ? env[key] : undefined;
};

/**
 * Where Chrome, Edge and Chromium usually live, in the order they are tried.
 * @param {{ platform: string, env: Record<string, string | undefined> }} where
 */
export function chromeCandidates({ platform, env }) {
  if (platform === 'win32') {
    const roots = ['ProgramFiles', 'ProgramFiles(x86)', 'LOCALAPPDATA'].map((n) => envValue(env, n)).filter(Boolean);
    const under = (tail) => roots.map((root) => path.win32.join(root, tail));
    return [
      ...under('Google\\Chrome\\Application\\chrome.exe'),
      ...under('Microsoft\\Edge\\Application\\msedge.exe'),
      ...under('Chromium\\Application\\chrome.exe'),
    ];
  }
  if (platform === 'darwin') {
    return [
      '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
      '/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge',
      '/Applications/Chromium.app/Contents/MacOS/Chromium',
    ];
  }
  return [
    '/usr/bin/google-chrome',
    '/usr/bin/google-chrome-stable',
    '/usr/bin/chromium',
    '/usr/bin/chromium-browser',
    '/snap/bin/chromium',
    '/usr/bin/microsoft-edge',
  ];
}

/**
 * The browser for the lab window: the one asked for, or the first found.
 * An explicit path that does not exist is `null` — never quietly another browser.
 */
export function findChrome(explicit, { platform = process.platform, env = process.env, exists = existsSync } = {}) {
  if (explicit) return exists(explicit) ? explicit : null;
  return chromeCandidates({ platform, env }).find((candidate) => exists(candidate)) ?? null;
}

/** The lab window's own Chrome profile, outside any checkout. */
export function profileDir({ platform = process.platform, env = process.env, home }) {
  if (platform === 'win32') {
    const local = envValue(env, 'LOCALAPPDATA') || path.win32.join(home, 'AppData', 'Local');
    return path.win32.join(local, 'bamdude-viewport-lab', 'profile');
  }
  if (platform === 'darwin') return path.posix.join(home, 'Library', 'Caches', 'bamdude-viewport-lab', 'profile');
  const cache = envValue(env, 'XDG_CACHE_HOME') || path.posix.join(home, '.cache');
  return path.posix.join(cache, 'bamdude-viewport-lab', 'profile');
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/** A DevTools port that answers, from the profile's DevToolsActivePort, or null. */
async function livePort(portFile) {
  if (!existsSync(portFile)) return null;
  const port = readFileSync(portFile, 'utf8').split('\n')[0].trim();
  try {
    const res = await fetch(`http://127.0.0.1:${port}/json/version`, { signal: AbortSignal.timeout(1000) });
    return res.ok ? port : null;
  } catch {
    return null;
  }
}

async function waitFor(what, timeoutMs, probe) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const value = await probe();
    if (value) return value;
    await sleep(100);
  }
  throw new Error(`${what} did not appear within ${Math.round(timeoutMs / 1000)} s`);
}

class Cdp {
  #ws;
  #next = 0;
  #pending = new Map();
  #closed = [];

  static async connect(url) {
    const ws = new WebSocket(url);
    await new Promise((resolve, reject) => {
      ws.addEventListener('open', resolve, { once: true });
      ws.addEventListener('error', () => reject(new Error('the DevTools connection failed')), { once: true });
    });
    return new Cdp(ws);
  }

  constructor(ws) {
    this.#ws = ws;
    ws.addEventListener('message', (event) => {
      const message = JSON.parse(event.data);
      const waiter = message.id && this.#pending.get(message.id);
      if (!waiter) return;
      this.#pending.delete(message.id);
      if (message.error) waiter.reject(new Error(message.error.message));
      else waiter.resolve(message.result);
    });
    ws.addEventListener('close', () => {
      for (const waiter of this.#pending.values()) waiter.reject(new Error('the lab window closed'));
      this.#pending.clear();
      for (const callback of this.#closed) callback();
    });
  }

  get isOpen() {
    return this.#ws.readyState === WebSocket.OPEN;
  }

  send(method, params = {}) {
    if (!this.isOpen) return Promise.reject(new Error('the lab window closed'));
    const id = ++this.#next;
    return new Promise((resolve, reject) => {
      this.#pending.set(id, { resolve, reject });
      this.#ws.send(JSON.stringify({ id, method, params }));
    });
  }

  onClose(callback) {
    this.#closed.push(callback);
  }

  close() {
    this.#ws.close();
  }
}

export class LabWindow {
  #cdp;
  #child;
  finger = false;

  /**
   * Opens the lab window on `url`, or a new one in the lab's Chrome that an
   * earlier run left open (the profile can have only one Chrome).
   * @param {{ exe: string, profile: string, url: string, token: string, headless?: boolean }} options
   *   `token` is the `window` parameter of `url`; it finds the page among Chrome's targets.
   */
  static async open({ exe, profile, url, token, headless = false }) {
    mkdirSync(profile, { recursive: true });
    const portFile = path.join(profile, 'DevToolsActivePort');
    let port = await livePort(portFile);
    let child = null;
    if (port) {
      await fetch(`http://127.0.0.1:${port}/json/new?${url}`, { method: 'PUT' });
    } else {
      rmSync(portFile, { force: true });
      const args = [
        '--remote-debugging-port=0',
        `--user-data-dir=${profile}`,
        '--no-first-run',
        '--no-default-browser-check',
        '--window-size=1600,1000',
      ];
      if (headless) args.push('--headless=new', url);
      else args.push(`--app=${url}`);
      child = spawn(exe, args, { stdio: 'ignore' });
      const failed = new Promise((_, reject) => child.once('error', reject));
      port = await Promise.race([waitFor('Chrome’s DevTools port', 15000, () => livePort(portFile)), failed]);
    }
    const target = await waitFor('the lab page in Chrome', 10000, async () => {
      const list = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
      return list.find((t) => t.type === 'page' && URL.canParse(t.url) && new URL(t.url).searchParams.get('window') === token);
    });
    const cdp = await Cdp.connect(target.webSocketDebuggerUrl);
    return new LabWindow(cdp, child);
  }

  constructor(cdp, child) {
    this.#cdp = cdp;
    this.#child = child;
  }

  get isOpen() {
    return this.#cdp.isOpen;
  }

  onClose(callback) {
    this.#cdp.onClose(callback);
  }

  /** Mouse as a finger: touch events from the mouse, `hover: none`, `pointer: coarse`. */
  async setFinger(on) {
    await this.#cdp.send('Emulation.setTouchEmulationEnabled', on ? { enabled: true, maxTouchPoints: 5 } : { enabled: false });
    await this.#cdp.send('Emulation.setEmitTouchEventsForMouse', { enabled: on, configuration: 'mobile' });
    this.finger = on;
  }

  focus() {
    return this.#cdp.send('Page.bringToFront');
  }

  /** For checks: an expression's value in the lab page. */
  async evaluate(expression) {
    const answer = await this.#cdp.send('Runtime.evaluate', { expression, returnByValue: true });
    return answer.result?.value;
  }

  /** Closes the connection, and the browser if this run started it. */
  close() {
    this.#cdp.close();
    this.#child?.kill();
  }
}
