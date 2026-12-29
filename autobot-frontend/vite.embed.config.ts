// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * Vite config for the standalone embed.js chat widget.
 *
 * Produces a single self-contained IIFE bundle:
 *   dist-embed/embed.js   (~80-120 kB gzipped, includes Vue 3 runtime)
 *
 * Usage in host pages:
 *   <script src="https://your-cdn.example.com/embed.js"
 *           data-api-url="https://autobot.example.com"
 *           data-org-id="acme"></script>
 */

import { fileURLToPath, URL } from 'node:url'
import { defineConfig, loadEnv } from 'vite'
import vue from '@vitejs/plugin-vue'
import { autobotUiResolve } from '../libs/autobot-ui/vite-resolve.ts'
import { addressDefines, USER_APP_KEPT_ADDRESSES } from '../libs/autobot-ui/client-env.ts'

const kitResolve = autobotUiResolve()

export default defineConfig(({ mode, command }) => ({
  plugins: [vue()],
  resolve: {
    preserveSymlinks: true,
    // #23299: @autobot/ui is resolved through the same shared helper as vite.config.js (#17959),
    // so one concept has one home. Without it the kit would resolve through node_modules (a
    // symlink to the main checkout in a worktree) and its bare imports would not dedupe to the
    // app's single vue. The embed graph does not import the kit today; this keeps it buildable
    // the day it does. (The alternative, a guard keeping src/embed free of the kit, was rejected.)
    dedupe: kitResolve.dedupe,
    alias: [
      ...kitResolve.alias,
      { find: '@', replacement: fileURLToPath(new URL('./src', import.meta.url)) },
      { find: 'vue', replacement: 'vue/dist/vue.esm-bundler.js' },
    ],
  },
  define: {
    // #16258: the widget is served to third-party pages; a build ships no server address.
    ...(command === 'build' ? addressDefines(loadEnv(mode, process.cwd(), ''), USER_APP_KEPT_ADDRESSES) : {}),
    // Silence Vue feature flags in the bundle
    __VUE_OPTIONS_API__: 'false',
    __VUE_PROD_DEVTOOLS__: 'false',
    __VUE_PROD_HYDRATION_MISMATCH_DETAILS__: 'false',
  },
  build: {
    outDir: 'dist-embed',
    emptyOutDir: true,
    lib: {
      entry: fileURLToPath(new URL('./src/embed/embed-entry.ts', import.meta.url)),
      name: 'AutobotEmbed',
      formats: ['iife'],
      fileName: () => 'embed.js',
    },
    rollupOptions: {
      // Bundle everything — no external deps; host pages have nothing
      external: [],
      output: {
        // Single file, no chunks
        inlineDynamicImports: true,
      },
    },
    cssCodeSplit: false,
    minify: 'esbuild',
    sourcemap: false,
    target: 'es2018',
  },
}))
