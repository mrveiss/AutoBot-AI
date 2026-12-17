#!/usr/bin/env node
// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * CI gate (#23299): record the gzip size of the embed bundle and fail above the budget.
 *
 * Run after `npm run build:embed`, from autobot-frontend/ (same cwd as embed-sri.mjs).
 * Appends a row to $GITHUB_STEP_SUMMARY when set.
 */

import { readFileSync, appendFileSync } from 'node:fs'
import { gzipSync } from 'node:zlib'

const DIST_FILE = 'dist-embed/embed.js'

// vite.embed.config.ts documents ~80-120 kB gzipped (Vue 3 runtime included). 150 KiB leaves
// ~25% headroom over the documented top end, so ordinary growth passes while a stray heavy
// dependency pulled into the widget (hundreds of kB) fails the build.
export const EMBED_GZIP_BUDGET_BYTES = 150 * 1024

let content
try {
  content = readFileSync(DIST_FILE)
} catch {
  console.error(`[embed-size] ERROR: ${DIST_FILE} not found — run build:embed first`)
  process.exit(1)
}

const gzipBytes = gzipSync(content, { level: 9 }).length
const kib = (n) => (n / 1024).toFixed(1)
const ok = gzipBytes <= EMBED_GZIP_BUDGET_BYTES
const line = `${DIST_FILE}: ${kib(gzipBytes)} KiB gzip (${gzipBytes} B) of ${kib(EMBED_GZIP_BUDGET_BYTES)} KiB budget — ${ok ? 'ok' : 'OVER BUDGET'}`

console.log(`[embed-size] ${line}`)
if (process.env.GITHUB_STEP_SUMMARY) {
  appendFileSync(process.env.GITHUB_STEP_SUMMARY, `### Embed bundle size\n\n${line}\n\n`)
}
if (!ok) {
  console.error('[embed-size] ERROR: embed bundle exceeds its gzip budget')
  process.exit(1)
}
