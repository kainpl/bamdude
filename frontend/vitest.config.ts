import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';
import os from 'node:os';
import path from 'path';

// Half the available parallelism on a developer machine, not vitest's default of all of it
// minus one. This does not detect physical cores: on a machine with two threads per core it
// comes to one worker per core, on one without SMT it is simply conservative. Measured on a
// 6-core / 12-thread workstation (2026-10-27): 11 jsdom workers made the same tests 2-25x
// slower than alone, and whichever one crossed its default budget that run failed — a page's
// first render past `findBy`'s 1 s, a synchronous source scan past the 5 s test timeout.
// v0.7.2 failed the same way; 6 workers passed every file. CI keeps the default: its runners
// never showed the failures.
const localWorkers = Math.max(1, Math.floor(os.availableParallelism() / 2));

export default defineConfig({
  plugins: [react()],
  test: {
    maxWorkers: process.env.CI ? undefined : localWorkers,
    // Console output only for a failing test: thousands of passing tests' logs buried the
    // failures and made the CI log itself slow to write (upstream e290a57c8).
    silent: 'passed-only',
    globals: true,
    // Node 25 and later have a `localStorage` of their own, undefined without a file to keep it in,
    // and it hides jsdom's: every test that touches it failed. Node 22.4 and later know the flag.
    execArgv: ['--no-experimental-webstorage'],
    environment: 'jsdom',
    environmentOptions: {
      jsdom: {
        url: 'http://localhost:3000',
      },
    },
    setupFiles: ['./src/__tests__/setup.ts'],
    include: ['src/**/*.{test,spec}.{js,mjs,cjs,ts,mts,cts,jsx,tsx}'],
    exclude: ['node_modules', 'dist'],
    coverage: {
      provider: 'v8',
      reporter: ['text', 'json', 'html'],
      include: ['src/**/*.{ts,tsx}'],
      exclude: [
        'src/**/*.test.{ts,tsx}',
        'src/**/*.spec.{ts,tsx}',
        'src/__tests__/**',
        'src/main.tsx',
        'src/vite-env.d.ts',
      ],
    },
  },
  resolve: {
    alias: {
      '@': path.resolve(__dirname, './src'),
    },
  },
});
