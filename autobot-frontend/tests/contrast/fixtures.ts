// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * A signed-in administrator and a stubbed backend for the rendered contrast check (#21745).
 * Nothing leaves the browser: `/api/**` is answered here and sockets are never connected.
 */
import type { Page, Route } from '@playwright/test';

export const CHAT_TITLE = 'Contrast fixture chat';
export const CHAT_MESSAGE = 'Contrast fixture message';
const CHAT_ID = '00000000-0000-4000-8000-000000021745';
const STAMP = '2026-01-01T00:00:00.000Z';

const SESSION = { id: CHAT_ID, chatId: CHAT_ID, title: CHAT_TITLE, createdTime: STAMP, lastModified: STAMP };
const MESSAGE = { id: 'contrast-message', sender: 'user', content: CHAT_MESSAGE, text: CHAT_MESSAGE, timestamp: STAMP };

/** The answers a view needs to render its label; every other request gets an empty object. */
const ANSWERS: Record<string, unknown> = {
  '/api/chat/sessions': { success: true, data: { sessions: [SESSION], count: 1, intentional_empty: false } },
  [`/api/chat/sessions/${CHAT_ID}`]: { success: true, data: { messages: [MESSAGE] } },
  '/api/marketplace/installed': { installed: ['first-plugin', 'second-plugin'] },
  '/api/marketplace/catalog': { entries: [] },
  '/api/marketplace/categories': { categories: [] },
  '/api/onboarding/status': { preset_applied: true },
  '/api/settings/telemetry': { enabled: false, anonymous_usage_stats: false, first_run_prompt_shown: true },
  '/api/health': { status: 'healthy' },
};

function answer(route: Route): Promise<void> {
  const path = new URL(route.request().url()).pathname;
  return route.fulfill({ json: ANSWERS[path] ?? {} });
}

function seedStorage(): void {
  const user = {
    id: 'contrast',
    username: 'contrast',
    displayName: 'Contrast',
    email: '',
    role: 'admin',
    createdAt: new Date().toISOString(),
    preferences: { accessibility: { highContrast: false, reducedMotion: true, fontSize: 'medium' } },
  };
  localStorage.setItem('autobot_auth', JSON.stringify({ isAuthenticated: true, token: 'contrast-check-token' }));
  localStorage.setItem('autobot_user', JSON.stringify(user));
  localStorage.setItem('autobot_telemetry_consent_shown', 'true');
}

export async function stubBackend(page: Page): Promise<void> {
  await page.addInitScript(seedStorage);
  await page.route((url) => url.pathname.startsWith('/api/'), answer);
  await page.routeWebSocket(/\/ws/, () => {});
}

/** Open a view with transitions off, so a theme switch is measured at its final colours. */
export async function openView(page: Page, path: string): Promise<void> {
  await page.goto(path);
  await page.addStyleTag({ content: '*, *::before, *::after { transition: none !important; animation: none !important; }' });
}
