/**
 * Test setup file for Vitest.
 *
 * Most test files run in jsdom and get setupDom.ts: jest-dom, MSW, i18n and the browser stubs. A file that needs no
 * DOM — a pure function, a source scan, a client that never touches the browser — says so on its first line with
 * `// @vitest-environment node` and runs without any of it. A file runs both of them anew, so they cost about 1.2 s
 * per file (CI, 2026-11-30: 487 s of jsdom and 480 s of this setup over 823 files on three workers); 180 files that
 * need neither took 85 s in jsdom and 23 s in node, every test in both. A marked file that reaches for the browser
 * fails at once («document is not defined», «localStorage is not defined»).
 */

if (typeof window !== 'undefined') {
  await import('./setupDom');
}
