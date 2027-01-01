// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { render, type RenderOptions } from '@testing-library/vue'
import { createTestingPinia } from '@pinia/testing'
import { createRouter, createMemoryHistory } from 'vue-router'
import { createI18n } from 'vue-i18n'
import { vi } from 'vitest'
import type { Component } from 'vue'

// Minimal i18n instance for tests (vue-i18n 11 requires app.use(i18n))
//
// #14860: built once for the module, not once per `renderComponent()` call.
// Every render used to construct a fresh instance and install it into a fresh
// app; `ChatInterface.test.ts` alone renders the full chat tree a dozen times.
// The messages are empty and no caller can reach this instance to mutate it —
// `renderComponent()` does not return it — so sharing it is safe.
const testI18n = createI18n({
  legacy: false,
  locale: 'en',
  fallbackLocale: 'en',
  messages: { en: {} },
  missingWarn: false,
  fallbackWarn: false,
})

// Common test routes for components that use router
const testRoutes = [
  { path: '/', name: 'home', component: { template: '<div>Home</div>' } },
  { path: '/about', name: 'about', component: { template: '<div>About</div>' } },
  { path: '/settings', name: 'settings', component: { template: '<div>Settings</div>' } },
  { path: '/terminal/:sessionId?', name: 'terminal', component: { template: '<div>Terminal</div>' } },
]

// Create test router
export const createTestRouter = (routes = testRoutes, initialEntries = ['/']) => {
  const router = createRouter({
    // Issue #156 Fix: createMemoryHistory() takes no arguments, use router.push() for initial route
    history: createMemoryHistory(),
    routes,
  })

  // For tests that need specific routes, push to the route first
  if (initialEntries.length > 0) {
    router.push(initialEntries[0])
  }

  return router
}

// Enhanced render function with common setup
// Issue #156 Fix: RenderOptions<C> requires 1 type argument
export interface CustomRenderOptions extends Omit<RenderOptions<Component>, 'global'> {
  router?: boolean
  pinia?: boolean
  global?: RenderOptions<Component>['global']
}

export const renderComponent = (
  component: Component,
  options: CustomRenderOptions = {}
) => {
  const { router = false, pinia = false, global = {}, ...renderOptions } = options

  // Issue #156 Fix: RenderOptions<C> requires 1 type argument
  const globalConfig: RenderOptions<Component>['global'] = {
    ...global,
    plugins: [
      ...(global.plugins || []),
      testI18n,
      ...(router ? [createTestRouter(undefined, ['/terminal/test-session'])] : []),
      ...(pinia ? [createTestingPinia({ createSpy: vi.fn })] : []),
    ],
  }

  return render(component, {
    ...renderOptions,
    global: globalConfig,
  })
}

// Helper to wait for Vue's nextTick and DOM updates
export const waitForUpdate = async () => {
  await new Promise(resolve => setTimeout(resolve, 0))
}

// Mock factory for API responses
export const createMockApiResponse = <T>(data: T, success = true) => ({
  success,
  data,
  error: success ? null : 'Mock error',
  timestamp: Date.now(),
})

// Mock factory for WebSocket events
export const createMockWebSocketEvent = (type: string, data: unknown) => ({
  type,
  data: JSON.stringify(data),
  timestamp: Date.now(),
})

// Mock factory for chat messages
export const createMockChatMessage = (overrides = {}) => ({
  id: `msg_${Array.from(crypto.getRandomValues(new Uint8Array(8)), b => b.toString(16).padStart(2, '0')).join('')}`,
  content: 'Test message content',
  sender: 'user',
  timestamp: Date.now(),
  type: 'text',
  ...overrides,
})

// Mock factory for chat sessions
export const createMockChatSession = (overrides = {}) => ({
  chatId: `chat_${Array.from(crypto.getRandomValues(new Uint8Array(8)), b => b.toString(16).padStart(2, '0')).join('')}`,
  name: 'Test Chat Session',
  messages: [],
  created: Date.now(),
  lastActive: Date.now(),
  ...overrides,
})

// Mock factory for workflow data
export const createMockWorkflow = (overrides = {}) => ({
  id: `workflow_${Array.from(crypto.getRandomValues(new Uint8Array(8)), b => b.toString(16).padStart(2, '0')).join('')}`,
  name: 'Test Workflow',
  status: 'pending',
  steps: [],
  created: Date.now(),
  ...overrides,
})

// Mock factory for settings data
export const createMockSettings = (overrides = {}) => ({
  chat: {
    auto_scroll: true,
    max_messages: 100,
    message_retention_days: 30,
  },
  backend: {
    host: 'localhost',
    port: 8001,
    timeout: 30000,
  },
  ui: {
    theme: 'light',
    sidebar_collapsed: false,
  },
  ...overrides,
})
