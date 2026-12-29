// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * The admin console build blanks server addresses through `define` (#16258).
 */
import { describe, it, expect, vi } from 'vitest'

// The config is called as a function; vite, its plugins and node:url are replaced, so no build starts.
const { env } = vi.hoisted(() => ({ env: {} as Record<string, string> }))
vi.mock('vite', () => ({ defineConfig: (config: unknown) => config, loadEnv: () => env }))
vi.mock('@vitejs/plugin-vue', () => ({ default: () => ({ name: 'vue' }) }))
vi.mock('node:url', () => ({ fileURLToPath: (url: unknown) => String(url), URL: globalThis.URL }))
vi.mock('../../../libs/autobot-ui/vite-resolve', () => ({ autobotUiResolve: () => ({ alias: [], dedupe: [] }) }))

type Config = (args: { mode: string; command: 'build' | 'serve' }) => { define: Record<string, string> }

// A glob, not an import statement: the type-check does not follow it into the config file.
const configs = import.meta.glob<{ default: Config }>('../../vite.config.ts')

Object.assign(env, {
  VITE_BACKEND_HOST: 'service.example.com',
  VITE_FRONTEND_HOST: 'app.example.com',
})

describe('admin console vite.config (#16258)', () => {
  it('blanks a server address in a build and keeps the user app host', async () => {
    const config = (await configs['../../vite.config.ts']()).default
    const { define } = config({ mode: 'production', command: 'build' })
    expect(define['import.meta.env.VITE_BACKEND_HOST']).toBe('""')
    expect(define).not.toHaveProperty(['import.meta.env.VITE_FRONTEND_HOST'])
  })
})
