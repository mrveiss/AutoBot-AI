// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// The shared design checks over this app's sources (#23967). Their own tests live in the main app and don't run for a
// change that touches only this one.
import { spawnSync } from 'node:child_process'
import { readdirSync } from 'node:fs'
import { dirname, join, relative, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, it, expect } from 'vitest'

const REPO = resolve(dirname(fileURLToPath(import.meta.url)), '../../../..')
const SOURCES = join(REPO, 'autobot-slm-frontend/src')

const files = readdirSync(SOURCES, { recursive: true, withFileTypes: true })
  .filter((entry) => entry.isFile() && /\.(vue|ts|css)$/.test(entry.name))
  .map((entry) => relative(REPO, join(entry.parentPath, entry.name)))

describe('the design checks', () => {
  it('find nothing that blocks in this app', { timeout: 120_000 }, () => {
    expect(files.length).toBeGreaterThan(300)
    const run = spawnSync(process.execPath, ['autobot-frontend/scripts/canonical_check.mjs', '--files', ...files], {
      cwd: REPO,
      encoding: 'utf-8',
    })
    expect(run.stderr).toContain('canonical-check: ') // it ran: the report goes to stderr
    expect(run.status, run.stderr).toBe(0)
  })
})
