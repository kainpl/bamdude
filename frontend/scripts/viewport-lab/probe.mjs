// Viewport Lab probe — runs inside the framed app, first in its <head>.
//
// It tells the panel which media conditions the app's styles use and which
// queries its code asks `matchMedia`, so the panel never keeps a breakpoint
// list of its own; and where the frame is, so the panel's address can hold it.
// A module script runs after parsing but before the app's own modules, which
// come after it in document order — early enough to wrap `matchMedia`.
//
// A window the app opens on one of its own pages opens as a lab tab beside
// this one (lib/popups.mjs). Opened outside the lab, the probe does nothing.

import { labTab } from '/__lab/lib/popups.mjs';

if (window.parent !== window) {
  const origin = location.origin;
  const css = new Set();
  const js = new Set();
  let timer = 0;

  const post = (message) => {
    try {
      window.parent.postMessage(message, origin);
    } catch {
      // The panel went away; nothing to tell.
    }
  };
  const flush = () => {
    timer = 0;
    post({ type: 'lab:conditions', css: [...css], js: [...js] });
  };
  const schedule = () => {
    if (!timer) timer = setTimeout(flush, 150);
  };

  const nativeOpen = window.open.bind(window);
  window.open = function open(url, target, features) {
    const tab = labTab(url, target, features, location.href);
    return tab ? nativeOpen(tab.url, target || '_blank', tab.features) : nativeOpen(url, target, features);
  };

  const nativeMatchMedia = window.matchMedia.bind(window);
  window.matchMedia = function matchMedia(query) {
    js.add(String(query));
    schedule();
    return nativeMatchMedia(query);
  };

  const walkRules = (rules) => {
    for (const rule of rules) {
      if (rule instanceof CSSMediaRule) css.add(rule.media.mediaText);
      if (rule instanceof CSSImportRule) {
        if (rule.media && rule.media.mediaText) css.add(rule.media.mediaText);
        if (rule.styleSheet) walkSheet(rule.styleSheet);
      }
      // Grouping and nested rules (@supports, @layer, CSS nesting) hold more.
      if (rule.cssRules) walkRules(rule.cssRules);
    }
  };
  const walkSheet = (sheet) => {
    if (sheet.media && sheet.media.mediaText) css.add(sheet.media.mediaText);
    let rules;
    try {
      rules = sheet.cssRules;
    } catch {
      return; // A cross-origin sheet keeps its rules to itself.
    }
    walkRules(rules);
  };
  let scanTimer = 0;
  const scan = () => {
    scanTimer = 0;
    // The styles are read whole each time: a rule removed by a hot update goes.
    css.clear();
    for (const sheet of document.styleSheets) walkSheet(sheet);
    schedule();
  };
  const scanSoon = () => {
    if (!scanTimer) scanTimer = setTimeout(scan, 300);
  };
  // Vite dev adds and rewrites <style> elements in the head from JS; a <link>
  // has rules only once loaded. The body is left alone: the app redraws it
  // every second, and a rescan there would read thousands of rules for nothing.
  new MutationObserver(scanSoon).observe(document.head, {
    childList: true,
    subtree: true,
    characterData: true,
    attributeFilter: ['media', 'href'],
  });
  document.addEventListener('load', scanSoon, true);
  window.addEventListener('load', scanSoon);
  scan();

  const reportLocation = () => post({ type: 'lab:location', path: location.pathname + location.search + location.hash });
  for (const name of ['pushState', 'replaceState']) {
    const original = history[name];
    history[name] = function (...args) {
      const result = original.apply(this, args);
      reportLocation();
      return result;
    };
  }
  window.addEventListener('popstate', reportLocation);
  window.addEventListener('hashchange', reportLocation);
  reportLocation();

  // The page's real size, as its media queries see it: innerWidth is a whole
  // number even when the frame is 767.35 px wide. Asked through the unwrapped
  // matchMedia, so the measuring adds no queries of its own to the report.
  const exact = (axis, rough) => {
    let lo = rough - 2;
    let hi = rough + 2;
    for (let i = 0; i < 24; i += 1) {
      const mid = (lo + hi) / 2;
      if (nativeMatchMedia(`(min-${axis}: ${mid}px)`).matches) lo = mid;
      else hi = mid;
    }
    return Math.round(lo * 100) / 100;
  };
  const measure = () =>
    post({
      type: 'lab:viewport',
      width: exact('width', window.innerWidth),
      height: exact('height', window.innerHeight),
      dpr: window.devicePixelRatio,
    });
  let measureTimer = 0;
  window.addEventListener('resize', () => {
    clearTimeout(measureTimer);
    measureTimer = setTimeout(measure, 150);
  });
  measure();

  // The panel's hide key works while the app has the focus.
  window.addEventListener(
    'keydown',
    (event) => {
      if (event.key === 'F9') {
        event.preventDefault();
        post({ type: 'lab:hotkey' });
      }
    },
    true,
  );
}
