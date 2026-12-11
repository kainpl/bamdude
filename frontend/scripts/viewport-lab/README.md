# Viewport Lab

Your running BamDude in a frame of any size, on a port of its own: phone,
tablet, laptop, Full HD, 2K, 4K or any width × height, with the app's own
breakpoints on a ruler and a real touch mode. Nothing to install – Node 22 or
newer is all it needs.

```bash
# BamDude as you develop it: backend on :8000, `npm run dev` on :5173
cd frontend
npm run viewport-lab
# → open http://127.0.0.1:5199/__lab/
```

| Option | Default | |
|---|---|---|
| `--target <url>` | `http://localhost:5173` | The BamDude to show: Vite dev, or a backend that serves `static/` itself (`http://localhost:8000`) |
| `--port <n>` | `5199` | The lab's own port, on `127.0.0.1` only |
| `--chrome <path>` | found | Chrome, Edge or Chromium for the lab window |

Pass options after `--`: `npm run viewport-lab -- --target http://localhost:8000`.

## What it does

- **Sizes.** Presets, a list of common phone, tablet and desktop sizes, any
  width × height, rotate. **Fit** scales a frame larger than the window down
  to fit it (the percentage is shown); off, the frame is 100 % and the stage
  scrolls. Drag the frame's right or bottom edge, or its corner, to resize.
- **Thresholds.** The ruler shows every width at which the app changes, read
  from the running app: each `@media` condition in its styles and each query
  its code gives `matchMedia` (hooks like `useIsMobile`). Nothing is listed in
  the lab, so a breakpoint you add shows up by itself – after a hot update for
  CSS, after **↻** (reload the frame) for a query in code. Hover a tick to see
  the conditions behind it; pick one for **−1 px** (the last width before it)
  and **= threshold** (the first width after); **◀ ▶** step through them.
  Height conditions get their own row when the app has any.
- **Sweep** walks the width down to 320 px and back at the chosen speed, to
  watch how smooth the transitions are.
- **Finger** makes the mouse a finger: touch events, `hover: none`,
  `pointer: coarse` – Chrome's own touch emulation, the one DevTools' device
  mode uses. It works only in the **lab window**: a Chrome window the lab opens
  with a profile of its own (in your user cache), which it can drive over the
  DevTools Protocol. Chrome does not allow that on your everyday profile, so an
  ordinary tab shows Finger switched off and an **Open lab window** button. The
  frame reloads when you switch it, since some parts read the pointer once.
  Sign in to BamDude once in the lab window; the profile keeps it.
- **F9** (or **Hide**) hides the bar; the small **Lab ▾** tab brings it back.
- The address holds the frame's page (`/__lab/?path=/printers`), so a reload
  keeps it. Opening `http://127.0.0.1:5199/printers` directly opens the lab
  on that page.
- **Windows the app opens** on its own pages – the Monitor, a camera – open
  as a lab tab beside this one, at the size the app asked for (the Monitor at
  1600×1000), so they can be tried at other sizes too. An empty window the app
  writes into (label printing), another site and a download open as the app
  asked. A link the app opens in a new tab (`target="_blank"`) opens without
  the panel. Each lab tab keeps its own size.

## Exact widths on a scaled screen

At a screen scale of 125 % or 150 %, a frame 767 CSS px wide cannot sit on
whole screen pixels (767 × 1.5 = 1150.5); the browser rounds it, and the page
inside is 767.35 px wide – `(max-width: 767px)` is then false at "767". The lab
zooms the frame so that the page inside has a whole-number pixel ratio (2 on
such a screen) and takes the zoom back out, so the frame keeps its size on
screen and every whole width is exact. The page in the frame therefore reports
`devicePixelRatio` 1 or 2, not your screen's. The probe measures the page's real
size with its own media queries; should it still differ from the size asked
for (another browser, say), the bar shows it in orange.

## What it does not do

It changes CSS width and height only. Pixel density, a mobile user agent, a
phone browser's own bars and the on-screen keyboard are not emulated – use
Chrome DevTools' device mode (Ctrl+Shift+M) for those.

## How it works

`server.mjs` serves the lab under `/__lab/` and passes every other request –
WebSockets included (Vite's HMR, `/api/v1/ws`) – to the target. In the app's
HTML it puts `probe.mjs` first in `<head>`; the probe reports media
conditions, `matchMedia` queries and the frame's location to the panel. BamDude
refuses to be framed (`frame-ancestors 'none'`); the lab relaxes that to
`'self'` in its own copy of each response only – the backend's and Vite's
headers do not change. `/sw.js` on the lab's port is a service worker that
removes itself, so BamDude's offline cache never settles on the lab's origin.

The lab listens on 127.0.0.1 only and answers only under its own names,
`127.0.0.1:<port>` and `localhost:<port>`; any other Host is refused (421), a
WebSocket too. A site whose name is rebound to 127.0.0.1 (DNS rebinding)
therefore cannot reach the lab or, through it, BamDude – the proxy sends the
target its own host name, so Vite's Host check would not catch it. The lab's
own API (lab window, Finger) also needs the lab's Origin on every POST.

A different port is a different origin: sign in once on the lab's address.

```bash
npm run test:viewport-lab   # node --test; the Finger test needs a local Chrome and is skipped without one
```
