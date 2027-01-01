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

// The listing's own shape (chat_history/session_listing.py): the sidebar reads `messages.length`.
const SESSION = {
  id: CHAT_ID,
  chatId: CHAT_ID,
  title: CHAT_TITLE,
  name: CHAT_TITLE,
  messages: [],
  messageCount: 1,
  createdAt: STAMP,
  createdTime: STAMP,
  updatedAt: STAMP,
  lastModified: STAMP,
  isActive: false,
};
const MESSAGE = { id: 'contrast-message', sender: 'user', content: CHAT_MESSAGE, text: CHAT_MESSAGE, timestamp: STAMP };

/** What a view needs to render, or reads as a list; every other request gets an empty object. */
const ANSWERS: Record<string, unknown> = {
  '/api/chat/sessions': { success: true, data: { sessions: [SESSION], count: 1, intentional_empty: false } },
  [`/api/chat/sessions/${CHAT_ID}`]: { success: true, data: { messages: [MESSAGE] } },
  '/api/marketplace/installed': { installed: ['first-plugin', 'second-plugin'] },
  '/api/marketplace/catalog': { entries: [] },
  '/api/marketplace/categories': { categories: [] },
  '/api/onboarding/status': { preset_applied: true },
  '/api/settings/telemetry': { enabled: false, anonymous_usage_stats: false, first_run_prompt_shown: true },
  '/api/health': { status: 'healthy' },
  '/api/system/health': { status: 'healthy' },
  '/api/chat/presets': [],
  '/api/approval-gates/pending': [],
  '/api/sessions/invitations/mine': { invitations: [] },
  '/api/voice/realtime/providers': { selected: '', providers: [] },
};

const answerFor = (path: string): unknown => ANSWERS[path] ?? {};

/** POST /api/batch-jobs/load (api/batch_dispatch.py): one result slot per requested GET, in order. */
function batchReply(requests: { endpoint: string }[]): unknown {
  return {
    results: requests.map(({ endpoint }) => ({
      endpoint,
      method: 'GET',
      status: 200,
      body: answerFor(endpoint),
      error: null,
      timing: 0,
      refused: false,
    })),
  };
}

function answer(route: Route): Promise<void> {
  const path = new URL(route.request().url()).pathname;
  if (path === '/api/batch-jobs/load') return route.fulfill({ json: batchReply(route.request().postDataJSON().requests) });
  return route.fulfill({ json: answerFor(path) });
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
