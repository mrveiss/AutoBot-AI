// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Both user-app builds blank server addresses through `define` (#16258).
 */
import { describe, it, expect, vi } from 'vitest'

// The config is called as a function; vite, its plugins and node:url are replaced, so no build starts.
const { env } = vi.hoisted(() => ({ env: {} as Record<string, string> }))
vi.mock('vite', () => ({ defineConfig: (config: unknown) => config, loadEnv: () => env }))
vi.mock('@vitejs/plugin-vue', () => ({ default: () => ({ name: 'vue' }) }))
// Under jsdom import.meta.url is no file URL and a real URL refuses it, so this one only keeps the path it is given.
vi.mock('node:url', () => ({
  fileURLToPath: (url: unknown) => String(url),
  URL: class {
    constructor(private readonly path: string) {}
    toString(): string {
      return this.path
    }
  },
}))
vi.mock('vite-plugin-vue-devtools', () => ({ default: () => ({ name: 'devtools' }) }))
vi.mock('../../../../libs/autobot-ui/vite-resolve', () => ({ autobotUiResolve: () => ({ alias: [], dedupe: [] }) }))

type Config = (args: { mode: string; command: 'build' | 'serve' }) => { define: Record<string, string> }

// A glob, not an import statement: the type-check does not follow it into the config files.
const configs = import.meta.glob<{ default: Config }>(['../../../vite.config.js', '../../../vite.embed.config.ts'])

Object.assign(env, {
  VITE_BACKEND_HOST: 'service.example.com',
  VITE_API_BASE_URL: 'https://api.example.com',
})

describe.each(['../../../vite.config.js', '../../../vite.embed.config.ts'])('%s (#16258)', (path) => {
  it('blanks a server address in a build and keeps the API address', async () => {
    const config = (await configs[path]()).default
    const { define } = config({ mode: 'production', command: 'build' })
    expect(define['import.meta.env.VITE_BACKEND_HOST']).toBe('""')
    expect(define).not.toHaveProperty(['import.meta.env.VITE_API_BASE_URL'])
  })

  it('leaves the development server its addresses', async () => {
    const config = (await configs[path]()).default
    const { define } = config({ mode: 'development', command: 'serve' })
    expect(define).not.toHaveProperty(['import.meta.env.VITE_BACKEND_HOST'])
  })
})
