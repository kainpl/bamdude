// Viewport Lab panel: the frame's size, the app's own thresholds, Finger.
//
// Thresholds come only from the probe inside the frame (probe.mjs): the media
// conditions of the app's styles and the queries its code gives matchMedia.
// The panel mirrors the probe's latest report, so a rule a hot update removed
// is gone from the ruler too.

import { COMMON, PRESETS, SCALES, commonEntryFor, savedScale } from '/__lab/lib/sizes.mjs';
import { thresholdsFromCondition } from '/__lab/lib/media.mjs';

const $ = (id) => document.getElementById(id);
const STORE = 'viewport-lab:state';
const MIN = 200;
const MAX_W = 7680;
const MAX_H = 4320;
const SWEEP_FLOOR = 320;

const frame = $('frame');
const params = new URLSearchParams(location.search);
const windowToken = params.get('window');

const saved = (() => {
  try {
    return JSON.parse(localStorage.getItem(STORE)) || {};
  } catch {
    return {};
  }
})();
const clampInt = (value, lo, hi, fallback) => {
  const n = Math.round(Number(value));
  return Number.isFinite(n) ? Math.min(hi, Math.max(lo, n)) : fallback;
};
// The lab window opens with the size of the tab that opened it (?width=&height=);
// it has a profile, and so a localStorage, of its own.
const state = {
  width: clampInt(params.get('width') ?? saved.width, MIN, MAX_W, 390),
  height: clampInt(params.get('height') ?? saved.height, MIN, MAX_H, 844),
  /** 'fit' or one of SCALES */
  scale: savedScale(saved),
  hidden: Boolean(saved.hidden),
  speed: [50, 100, 200, 400].includes(saved.speed) ? saved.speed : 100,
};
const save = () =>
  localStorage.setItem(
    STORE,
    JSON.stringify({ width: state.width, height: state.height, scale: state.scale, hidden: state.hidden, speed: state.speed }),
  );
// Taken once: from here on the size is this window's own.
if (params.has('width') || params.has('height')) {
  params.delete('width');
  params.delete('height');
  history.replaceState(null, '', `/__lab/?${params}`);
  save();
}

/** axis → Map(px → { css: Set<string>, js: Set<string> }) */
let thresholds = { width: new Map(), height: new Map() };
let picked = null;
let dragScale = null;
let sweep = null;

// ---- size and scale ---------------------------------------------------------

/** The scale at which the frame fits this window, never above 100 %. */
function fitScale() {
  const stage = $('stage');
  // The stage's padding and the resize handles that stick out of the frame.
  const room = 42;
  return Math.min(1, (stage.clientWidth - room) / state.width, (stage.clientHeight - room) / state.height);
}

function currentScale() {
  if (dragScale) return dragScale;
  return state.scale === 'fit' ? fitScale() : state.scale;
}

// ⚠️ At a screen scale of 125 % or 150 % a frame 767 CSS px wide cannot sit on
// whole device pixels (767 × 1.5 = 1150.5): Chrome rounds it and the page inside
// is 767.35 px wide, so `(max-width: 767px)` is false at "767". Zooming the frame
// by ceil(dpr) / dpr gives the page inside a whole-number pixel ratio (2 at
// 1.25 and 1.5), where every whole CSS width is exact; the transform takes the
// zoom back out, so the frame keeps its size on screen. Measured 2026-12-11 at
// 1, 1.25, 1.5 and 2. The probe still measures the real width (lab:viewport).
function frameZoom() {
  const dpr = window.devicePixelRatio || 1;
  return Math.ceil(dpr) / dpr;
}

function layout() {
  const scale = Math.max(0.05, currentScale());
  const zoom = frameZoom();
  frame.style.width = `${state.width}px`;
  frame.style.height = `${state.height}px`;
  frame.style.zoom = zoom === 1 ? '' : String(zoom);
  frame.style.transform = scale / zoom === 1 ? '' : `scale(${scale / zoom})`;
  const box = $('box');
  box.style.width = `${state.width * scale}px`;
  box.style.height = `${state.height * scale}px`;
  $('width').value = state.width;
  $('height').value = state.height;
  renderScale(scale);
  document.title = `Viewport Lab · ${state.width}×${state.height}`;
  for (const button of $('presets').children) {
    const { width, height } = button.dataset;
    const w = Number(width);
    const h = Number(height);
    button.classList.toggle(
      'on',
      (w === state.width && h === state.height) || (h === state.width && w === state.height),
    );
  }
  renderCommon();
  renderRuler('width');
  renderRuler('height');
  renderPicked();
  renderActual();
}

// Fit names the scale it comes to, chosen or not (while dragging, the one held).
function renderScale(scale) {
  const select = $('scale');
  const fit = state.scale === 'fit' ? scale : fitScale();
  select.options[0].textContent = `Fit · ${Math.round(fit * 100)} %`;
  select.value = String(state.scale);
}

// A size of its own (typed, dragged, swept) shows the list's placeholder.
function renderCommon() {
  const entry = commonEntryFor(state.width, state.height);
  $('common').value = entry ? `${entry.width}x${entry.height}` : '';
}

/** What the page inside last measured, by its own media queries. */
let actual = null;

function renderActual() {
  const box = $('actual');
  const off =
    actual && !sweep && !dragScale && (Math.abs(actual.width - state.width) >= 0.05 || Math.abs(actual.height - state.height) >= 0.05);
  box.textContent = off ? `frame is ${actual.width} × ${actual.height} px` : '';
  box.title = off
    ? `The page inside measures ${actual.width} × ${actual.height} CSS px (device pixel ratio ${actual.dpr}), not the size asked for: ` +
      'this browser rounds the frame to whole device pixels. Thresholds right at this width may answer for the rounded size.'
    : '';
}

// The screen's pixel ratio changes with browser zoom or another monitor; the frame's zoom follows.
function watchPixelRatio() {
  matchMedia(`(resolution: ${window.devicePixelRatio}dppx)`).addEventListener(
    'change',
    () => {
      layout();
      watchPixelRatio();
    },
    { once: true },
  );
}

function setSize(width, height) {
  state.width = clampInt(width, MIN, MAX_W, state.width);
  state.height = clampInt(height, MIN, MAX_H, state.height);
  // The last measurement was of the old size; the probe sends a new one after the resize.
  actual = null;
  save();
  layout();
}

// ---- thresholds ---------------------------------------------------------------

function takeConditions({ css = [], js = [] }) {
  const next = { width: new Map(), height: new Map() };
  const add = (text, source) => {
    for (const { axis, px } of thresholdsFromCondition(text)) {
      if (!next[axis].has(px)) next[axis].set(px, { css: new Set(), js: new Set() });
      next[axis].get(px)[source].add(text);
    }
  };
  for (const text of css) add(text, 'css');
  for (const text of js) add(text, 'js');
  thresholds = next;
  if (picked !== null && !thresholds.width.has(picked)) picked = null;
  layout();
}

const sortedWidths = () => [...thresholds.width.keys()].sort((a, b) => a - b);

function describe(px, sources) {
  const lines = [`${px} px – the first width on the other side`];
  for (const text of sources.css) lines.push(`CSS  @media ${text}`);
  for (const text of sources.js) lines.push(`JS   matchMedia(${text})`);
  return lines.join('\n');
}

function renderRuler(axis) {
  const track = $(`ruler-${axis}`);
  const map = thresholds[axis];
  if (axis === 'height') $('height-row').hidden = map.size === 0;
  track.replaceChildren();
  const values = [...map.keys()].sort((a, b) => a - b);
  const current = axis === 'width' ? state.width : state.height;
  // The track spans the app's own thresholds (and the frame, when it is wider):
  // a fixed 4K span left most thresholds crowded into its first third.
  const lo = MIN;
  const hi = Math.max(current + 40, ...values.map((v) => v + 120), lo + 400);
  const at = (px) => ((px - lo) / (hi - lo)) * 100;
  const trackWidth = track.clientWidth || 1;
  const ROOM = 30;
  // The picked threshold's label wins; its neighbours give way.
  const pickedAt = axis === 'width' && picked !== null ? (at(picked) / 100) * trackWidth : null;
  let lastLabel = -Infinity;
  for (const px of values) {
    const tick = document.createElement('button');
    tick.type = 'button';
    tick.className = 'tick';
    if (axis === 'width' && px === picked) tick.classList.add('picked');
    tick.style.left = `${at(px)}%`;
    tick.title = describe(px, map.get(px));
    const position = (at(px) / 100) * trackWidth;
    const label = document.createElement('span');
    label.textContent = String(px);
    // A label with no room shows on hover and when picked; the tick is always there.
    const isPicked = axis === 'width' && px === picked;
    const nearPicked = pickedAt !== null && !isPicked && Math.abs(position - pickedAt) < ROOM;
    if (isPicked || (!nearPicked && position - lastLabel >= ROOM)) lastLabel = position;
    else label.className = 'crowded';
    tick.append(label);
    tick.addEventListener('click', () => {
      stopSweep();
      if (axis === 'width') {
        picked = px;
        setSize(px, state.height);
      } else setSize(state.width, px);
    });
    track.append(tick);
  }
  const marker = document.createElement('div');
  marker.className = 'marker';
  marker.style.left = `${at(current)}%`;
  track.append(marker);
}

function renderPicked() {
  const box = $('picked');
  box.replaceChildren();
  if (picked === null) {
    const hint = document.createElement('span');
    hint.className = 'muted';
    hint.textContent = thresholds.width.size ? 'Pick a threshold' : 'Waiting for the app…';
    box.append(hint);
    return;
  }
  const before = document.createElement('button');
  before.type = 'button';
  before.textContent = `${picked - 1} (−1 px)`;
  before.title = 'The last width before this threshold';
  before.classList.toggle('on', state.width === picked - 1);
  before.addEventListener('click', () => setSize(picked - 1, state.height));
  const on = document.createElement('button');
  on.type = 'button';
  on.textContent = `${picked} (= threshold)`;
  on.title = describe(picked, thresholds.width.get(picked));
  on.classList.toggle('on', state.width === picked);
  on.addEventListener('click', () => setSize(picked, state.height));
  box.append(before, on);
}

function step(direction) {
  stopSweep();
  const values = sortedWidths();
  const target =
    direction < 0 ? values.filter((v) => v < state.width).pop() : values.find((v) => v > state.width);
  if (target === undefined) return;
  picked = target;
  setSize(target, state.height);
}

// ---- sweep --------------------------------------------------------------------

function stopSweep() {
  if (!sweep) return;
  cancelAnimationFrame(sweep.frame);
  const { from } = sweep;
  sweep = null;
  $('sweep').textContent = '▶ Sweep';
  $('sweep').classList.remove('on');
  setSize(from, state.height);
}

function startSweep() {
  const from = state.width;
  sweep = { from, width: from, down: from > SWEEP_FLOOR, last: performance.now(), frame: 0 };
  $('sweep').textContent = '■ Stop';
  $('sweep').classList.add('on');
  const tick = (now) => {
    if (!sweep) return;
    const dt = Math.min(0.1, (now - sweep.last) / 1000);
    sweep.last = now;
    sweep.width += (sweep.down ? -1 : 1) * state.speed * dt;
    if (sweep.down && sweep.width <= SWEEP_FLOOR) {
      sweep.width = SWEEP_FLOOR;
      sweep.down = false;
    } else if (!sweep.down && sweep.width >= from) {
      stopSweep();
      return;
    }
    state.width = Math.round(sweep.width);
    layout();
    sweep.frame = requestAnimationFrame(tick);
  };
  sweep.frame = requestAnimationFrame(tick);
}

// ---- drag the frame's edges -----------------------------------------------------

for (const handle of document.querySelectorAll('.handle')) {
  handle.addEventListener('pointerdown', (event) => {
    event.preventDefault();
    stopSweep();
    const axis = handle.dataset.drag;
    const start = { x: event.clientX, y: event.clientY, width: state.width, height: state.height };
    // The scale stays as it was while dragging, or the edge would run from the pointer.
    dragScale = Math.max(0.05, currentScale());
    // The shield covers the frame, whose document would otherwise take the moves;
    // listening on the window works with or without pointer capture.
    $('shield').hidden = false;
    try {
      handle.setPointerCapture(event.pointerId);
    } catch {
      // A pointer the browser does not track (a synthetic event): the window still hears it.
    }
    const move = (e) => {
      const width = axis.includes('x') ? start.width + (e.clientX - start.x) / dragScale : start.width;
      const height = axis.includes('y') ? start.height + (e.clientY - start.y) / dragScale : start.height;
      setSize(width, height);
    };
    const up = () => {
      window.removeEventListener('pointermove', move);
      window.removeEventListener('pointerup', up);
      window.removeEventListener('pointercancel', up);
      dragScale = null;
      $('shield').hidden = true;
      layout();
    };
    window.addEventListener('pointermove', move);
    window.addEventListener('pointerup', up);
    window.addEventListener('pointercancel', up);
  });
}

// ---- the bar ----------------------------------------------------------------------

function setHidden(hidden) {
  state.hidden = hidden;
  save();
  $('bar').hidden = hidden;
  $('show').hidden = !hidden;
  layout();
}

for (const preset of PRESETS) {
  const button = document.createElement('button');
  button.type = 'button';
  button.textContent = preset.label;
  button.title = `${preset.width}×${preset.height}`;
  button.dataset.width = String(preset.width);
  button.dataset.height = String(preset.height);
  button.addEventListener('click', () => {
    stopSweep();
    setSize(preset.width, preset.height);
  });
  $('presets').append(button);
}

{
  const select = $('common');
  const placeholder = new Option('Common sizes…', '');
  select.append(placeholder);
  const groups = new Map();
  for (const size of COMMON) {
    if (!groups.has(size.group)) {
      const group = document.createElement('optgroup');
      group.label = size.group;
      groups.set(size.group, group);
      select.append(group);
    }
    groups.get(size.group).append(new Option(`${size.width}×${size.height} · ${size.label}`, `${size.width}x${size.height}`));
  }
  // The list shows the size the frame is at (layout → renderCommon), so it is not reset here.
  select.addEventListener('change', () => {
    const [width, height] = select.value.split('x').map(Number);
    if (!width) return;
    stopSweep();
    setSize(width, height);
  });
}

$('width').addEventListener('change', (e) => setSize(e.target.value, state.height));
$('height').addEventListener('change', (e) => setSize(state.width, e.target.value));
$('rotate').addEventListener('click', () => {
  stopSweep();
  setSize(state.height, state.width);
});
{
  const select = $('scale');
  select.append(new Option('Fit', 'fit'));
  for (const scale of SCALES) select.append(new Option(`${Math.round(scale * 100)} %`, String(scale)));
  select.addEventListener('change', () => {
    state.scale = select.value === 'fit' ? 'fit' : Number(select.value);
    save();
    layout();
  });
}
$('reload').addEventListener('click', () => frame.contentWindow?.location.reload());
$('hide').addEventListener('click', () => setHidden(true));
$('show').addEventListener('click', () => setHidden(false));
$('prev').addEventListener('click', () => step(-1));
$('next').addEventListener('click', () => step(1));
$('speed').value = String(state.speed);
$('speed').addEventListener('change', (e) => {
  state.speed = Number(e.target.value);
  save();
});
$('sweep').addEventListener('click', () => (sweep ? stopSweep() : startSweep()));
document.addEventListener('keydown', (event) => {
  if (event.key === 'F9') {
    event.preventDefault();
    setHidden(!state.hidden);
  }
});
new ResizeObserver(() => layout()).observe($('stage'));

// ---- the frame ------------------------------------------------------------------

function framePath() {
  const path = params.get('path') || '/';
  // Only a path of this origin: `//host` would be another site in the frame.
  return path.startsWith('/') && !path.startsWith('//') ? path : '/';
}

window.addEventListener('message', (event) => {
  if (event.origin !== location.origin || event.source !== frame.contentWindow) return;
  const data = event.data || {};
  if (data.type === 'lab:conditions') takeConditions(data);
  else if (data.type === 'lab:viewport') {
    actual = { width: data.width, height: data.height, dpr: data.dpr };
    renderActual();
  } else if (data.type === 'lab:hotkey') setHidden(!state.hidden);
  else if (data.type === 'lab:location' && typeof data.path === 'string') {
    params.set('path', data.path);
    history.replaceState(null, '', `/__lab/?${params}`);
  }
});

// ---- Finger -----------------------------------------------------------------------

async function api(method, name, body) {
  try {
    const res = await fetch(`/__lab/api/${name}`, {
      method,
      headers: body ? { 'content-type': 'application/json' } : {},
      body: body ? JSON.stringify(body) : undefined,
    });
    const data = await res.json().catch(() => ({}));
    return { ok: res.ok, status: res.status, data };
  } catch (error) {
    return { ok: false, status: 0, data: { reason: error.message } };
  }
}

async function renderFinger(note) {
  const box = $('finger');
  const query = windowToken ? `?window=${encodeURIComponent(windowToken)}` : '';
  const { ok, data } = await api('GET', `state${query}`);
  box.replaceChildren();
  const finger = document.createElement('button');
  finger.type = 'button';
  finger.textContent = '☝ Finger';
  box.append(finger);
  if (!ok) {
    finger.disabled = true;
    finger.title = 'The lab server answers no API – start it with npm run viewport-lab';
    return;
  }
  if (data.labWindow) {
    finger.classList.toggle('on', data.finger);
    finger.title = data.finger
      ? 'The mouse is a finger: touch events, no hover, coarse pointer. Click to switch off.'
      : 'Make the mouse a finger (Chrome touch emulation). The frame reloads.';
    finger.addEventListener('click', async () => {
      finger.disabled = true;
      const answer = await api('POST', 'finger', { on: !data.finger, window: windowToken });
      if (answer.ok) frame.contentWindow?.location.reload();
      await renderFinger(answer.ok ? null : answer.data.reason);
    });
  } else {
    finger.disabled = true;
    finger.title = 'Finger works in the lab window: a Chrome window this lab opens with touch emulation.';
    const open = document.createElement('button');
    open.type = 'button';
    open.textContent = 'Open lab window';
    open.disabled = !data.chromeFound;
    open.title = data.chromeFound
      ? 'Opens a Chrome window with its own profile; Finger works there'
      : 'No Chrome, Edge or Chromium found – run the lab with --chrome <path>';
    open.addEventListener('click', async () => {
      open.disabled = true;
      const answer = await api('POST', 'window', { path: framePath(), width: state.width, height: state.height });
      await renderFinger(answer.ok ? 'The lab window is open.' : answer.data.reason || 'Could not open the lab window.');
    });
    box.append(open);
  }
  if (note) {
    const text = document.createElement('span');
    text.className = 'note';
    text.textContent = note;
    box.append(text);
  }
}

// ---- start --------------------------------------------------------------------------

$('bar').hidden = state.hidden;
$('show').hidden = !state.hidden;
frame.src = framePath();
layout();
watchPixelRatio();
renderFinger();
window.addEventListener('focus', () => renderFinger());
