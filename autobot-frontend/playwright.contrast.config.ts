// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Rendered contrast check (#21745): text-on-primary measured in a browser under every theme
 * and accent. Separate from playwright.config.ts (live backend, seven browser projects):
 * this one needs only the built app (`npm run build-only`, then `npm run test:contrast`),
 * served by `vite preview`, with every backend answer stubbed by the spec.
 */
import { defineConfig, devices } from '@playwright/test';

// CONTRAST_PORT moves it when the preview server's usual port is taken.
const PORT = Number(process.env.CONTRAST_PORT ?? 4173);
const BASE_URL = `http://localhost:${PORT}`;

export default defineConfig({
  testDir: './tests/contrast',
  forbidOnly: !!process.env.CI,
  // A measured colour does not flake, and a retry would overwrite the ratio table.
  retries: 0,
  workers: 1,
  timeout: 120_000,
  expect: { timeout: 15_000 },
  reporter: process.env.CI ? 'github' : 'list',
  use: {
    ...devices['Desktop Chrome'],
    baseURL: BASE_URL,
    // An unreachable label fails in seconds, not at the test's limit.
    actionTimeout: 15_000,
    navigationTimeout: 30_000,
    // A service worker would answer requests before the spec's stubs see them.
    serviceWorkers: 'block',
    contextOptions: { reducedMotion: 'reduce' },
    trace: 'retain-on-failure',
  },
  webServer: {
    command: `npm run preview -- --port ${PORT} --strictPort`,
    url: BASE_URL,
    reuseExistingServer: !process.env.CI,
    timeout: 120_000,
  },
});
