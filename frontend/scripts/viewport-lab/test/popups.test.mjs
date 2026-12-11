import assert from 'node:assert/strict';
import { test } from 'node:test';

import { labTab } from '../lib/popups.mjs';

const BASE = 'http://127.0.0.1:5199/printers';
const tabUrl = (tab) => new URL(tab.url, BASE);

test("the Monitor's popup becomes a lab tab at the size it asked for", () => {
  const tab = labTab('/monitor?view=printers', '_blank', 'popup,width=1600,height=1000', BASE);
  const url = tabUrl(tab);
  assert.equal(url.pathname, '/__lab/');
  assert.equal(url.searchParams.get('path'), '/monitor?view=printers');
  assert.equal(url.searchParams.get('width'), '1600');
  assert.equal(url.searchParams.get('height'), '1000');
  // No popup features: the browser opens a tab, not a small window.
  assert.equal(tab.features, '');
});

test("a page's hash goes along (the Monitor's kiosk token lives there)", () => {
  const tab = labTab('/monitor?view=queues#token=abc', '_blank', '', BASE);
  assert.equal(tabUrl(tab).searchParams.get('path'), '/monitor?view=queues#token=abc');
});

test('a relative or absolute address of this origin is a page of the app', () => {
  assert.equal(tabUrl(labTab('camera/7', 'camera-printer-7', '', BASE)).searchParams.get('path'), '/camera/7');
  assert.equal(tabUrl(labTab('http://127.0.0.1:5199/queue', undefined, undefined, BASE)).searchParams.get('path'), '/queue');
});

test('noopener and noreferrer stay; sizes without a number are left out', () => {
  const tab = labTab('/camera/7', 'camera-printer-7', 'width=640, height=abc, menubar=no,noopener', BASE);
  assert.equal(tab.features, 'noopener');
  assert.equal(tabUrl(tab).searchParams.get('width'), '640');
  assert.equal(tabUrl(tab).searchParams.has('height'), false);
  assert.equal(labTab('/queue', '_blank', 'noopener=0,noreferrer', BASE).features, 'noreferrer');
});

test('what is not a page of the app opens as the app asked', () => {
  // An empty window the app writes into (label printing).
  assert.equal(labTab('', '_blank', undefined, BASE), null);
  assert.equal(labTab(undefined, undefined, undefined, BASE), null);
  // Another site, a download, the lab itself, the kill switch.
  assert.equal(labTab('https://makerworld.com/x', '_blank', '', BASE), null);
  assert.equal(labTab('//makerworld.com/x', '_blank', '', BASE), null);
  assert.equal(labTab('/api/v1/archives/1/download', '_blank', '', BASE), null);
  assert.equal(labTab('/__lab/?path=%2F', '_blank', '', BASE), null);
  assert.equal(labTab('/sw.js', '_blank', '', BASE), null);
  assert.equal(labTab('javascript:void(0)', '_blank', '', BASE), null);
});

test('a page opened in the frame itself stays in the frame', () => {
  for (const target of ['_self', '_parent', '_top', '_SELF']) {
    assert.equal(labTab('/queue', target, '', BASE), null, target);
  }
});
