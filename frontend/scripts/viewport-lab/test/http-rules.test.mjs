import { test } from 'node:test';
import assert from 'node:assert/strict';

import { injectProbe, isLabHost, labRedirect, rewriteAppHeaders, PROBE_TAG } from '../lib/http-rules.mjs';

const BACKEND_CSP =
  "default-src 'self'; script-src 'self' 'nonce-abc'; frame-src 'self' http: https:; frame-ancestors 'none';";

test('the lab answers only under its own names, at its own port', () => {
  assert.equal(isLabHost('127.0.0.1:5199', 5199), true);
  assert.equal(isLabHost('localhost:5199', 5199), true);
  assert.equal(isLabHost('LocalHost:5199', 5199), true);
  // A site rebound to 127.0.0.1 (DNS rebinding) keeps its own name in Host.
  assert.equal(isLabHost('evil.example:5199', 5199), false);
  assert.equal(isLabHost('127.0.0.1.nip.io:5199', 5199), false);
  assert.equal(isLabHost('127.0.0.1:5198', 5199), false);
  assert.equal(isLabHost('127.0.0.1', 5199), false);
  assert.equal(isLabHost(undefined, 5199), false);
  assert.equal(isLabHost('', 5199), false);
  // Port 80 is left out of Host by the browser.
  assert.equal(isLabHost('127.0.0.1', 80), true);
});

test('the app may be framed by the lab, and only the framing rule changes', () => {
  const out = rewriteAppHeaders({
    'content-security-policy': BACKEND_CSP,
    'x-frame-options': 'SAMEORIGIN',
    'x-content-type-options': 'nosniff',
  });
  assert.equal(
    out['content-security-policy'],
    "default-src 'self'; script-src 'self' 'nonce-abc'; frame-src 'self' http: https:; frame-ancestors 'self';",
  );
  assert.equal(out['x-frame-options'], undefined);
  assert.equal(out['x-content-type-options'], 'nosniff');
});

test('a policy without a framing rule is left as it is', () => {
  const csp = "default-src 'self'";
  assert.equal(rewriteAppHeaders({ 'content-security-policy': csp })['content-security-policy'], csp);
  assert.deepEqual(rewriteAppHeaders({ 'cache-control': 'no-store' }), { 'cache-control': 'no-store' });
});

test('the probe goes first into the head, once', () => {
  assert.equal(injectProbe('<html><head><title>x</title></head></html>'), `<html><head>${PROBE_TAG}<title>x</title></head></html>`);
  assert.equal(injectProbe('<head lang="en">\n<meta>'), `<head lang="en">${PROBE_TAG}\n<meta>`);
  assert.equal(injectProbe('<p>no head</p>'), `${PROBE_TAG}<p>no head</p>`);
  const once = injectProbe('<head></head>');
  assert.equal(injectProbe(once), once);
});

const typed = { 'sec-fetch-dest': 'document', 'sec-fetch-mode': 'navigate', 'sec-fetch-site': 'none' };

test('an address the person opened becomes the lab with that path', () => {
  assert.equal(labRedirect({ method: 'GET', url: '/printers?x=1', headers: typed }), '/__lab/?path=%2Fprinters%3Fx%3D1');
  assert.equal(labRedirect({ method: 'GET', url: '/', headers: typed }), '/__lab/?path=%2F');
});

test('windows the app opens, frames, the lab itself and non-GETs stay as they are', () => {
  assert.equal(labRedirect({ method: 'GET', url: '/camera/3', headers: { ...typed, 'sec-fetch-site': 'same-origin' } }), null);
  assert.equal(labRedirect({ method: 'GET', url: '/printers', headers: { ...typed, 'sec-fetch-dest': 'iframe' } }), null);
  assert.equal(labRedirect({ method: 'GET', url: '/__lab/', headers: typed }), null);
  assert.equal(labRedirect({ method: 'POST', url: '/printers', headers: typed }), null);
  assert.equal(labRedirect({ method: 'GET', url: '/printers', headers: {} }), null);
});
